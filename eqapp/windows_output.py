"""Point Windows' default playback device at the equalizer's capture device.

WASAPI loopback cannot replace the mix the user is listening to. The working
detour is: make a silent device the Windows default, capture its loopback, EQ
it, and play the result to the real speakers. This module is the 'make it the
Windows default' step, using the same PolicyConfig interface SoundSwitch and
EarTrumpet use. The three roles (console, multimedia, communications) all have
to move or a video player will keep the dry mix.
"""

from __future__ import annotations

import atexit
import json
from dataclasses import dataclass
from pathlib import Path

import ctypes

from comtypes import CLSCTX_ALL, COMMETHOD, CoCreateInstance, GUID, HRESULT, IUnknown
from ctypes import POINTER, c_int
from ctypes.wintypes import BOOL, DWORD, LPCWSTR, LPWSTR, WORD

from .routing import normalize_endpoint_name

# Where the "we currently hold the Windows default" record lives.
#
# This file is the difference between a recoverable app and one that silently
# breaks the machine's audio. Taking over the default output is a change to a
# system setting that outlives our process: if the app is force-killed, crashes,
# or the machine loses power mid-session, restore() never runs and Windows is
# left playing everything into a silent virtual device. The user then has no
# sound, no error, and no reason to connect it to an equalizer they closed.
#
# Writing the previous devices down *before* switching means the next launch can
# always put things back, whatever happened to the last one.
TAKEOVER_STATE_FILE = Path(__file__).resolve().parent.parent / "presets" / "takeover_state.json"

# MMDevice / PolicyConfig COM identities. These are undocumented-but-stable
# Windows interfaces; they are what every userspace default-device switcher uses.
CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
CLSID_PolicyConfigClient = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")
IID_IPolicyConfig = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")

eRender = 0
DEVICE_STATE_ACTIVE = 0x1
STGM_READ = 0
E_ROLES = (0, 1, 2)  # console, multimedia, communications

PKEY_Device_FriendlyName = GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}")
PKEY_FRIENDLY_PID = 14


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", DWORD)]


# PROPVARIANT is enough of a VARIANT for VT_LPWSTR (31) friendly names.
class PROPVARIANT(ctypes.Structure):
    class _Data(ctypes.Union):
        _fields_ = [
            ("pwszVal", LPWSTR),
            ("pszVal", ctypes.c_char_p),
            ("ulVal", DWORD),
        ]

    _anonymous_ = ("data",)
    _fields_ = [
        ("vt", WORD),
        ("wReserved1", WORD),
        ("wReserved2", WORD),
        ("wReserved3", WORD),
        ("data", _Data),
    ]


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = (
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(DWORD), "cProps")),
        COMMETHOD([], HRESULT, "GetAt", (["in"], DWORD, "iProp"),
                  (["out"], POINTER(PROPERTYKEY), "pkey")),
        COMMETHOD([], HRESULT, "GetValue", (["in"], POINTER(PROPERTYKEY), "key"),
                  (["out"], POINTER(PROPVARIANT), "pv")),
        COMMETHOD([], HRESULT, "SetValue", (["in"], POINTER(PROPERTYKEY), "key"),
                  (["in"], POINTER(PROPVARIANT), "propvar")),
        COMMETHOD([], HRESULT, "Commit"),
    )


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = (
        COMMETHOD([], HRESULT, "Activate",
                  (["in"], POINTER(GUID), "iid"),
                  (["in"], DWORD, "dwClsCtx"),
                  (["in"], c_int, "pActivationParams"),
                  (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
        COMMETHOD([], HRESULT, "OpenPropertyStore",
                  (["in"], DWORD, "stgmAccess"),
                  (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties")),
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(LPWSTR), "ppstrId")),
        COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(DWORD), "pdwState")),
    )


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387FC4}")
    _methods_ = (
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(DWORD), "pcDevices")),
        COMMETHOD([], HRESULT, "Item",
                  (["in"], DWORD, "nDevice"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
    )


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = (
        COMMETHOD([], HRESULT, "EnumAudioEndpoints",
                  (["in"], c_int, "dataFlow"),
                  (["in"], DWORD, "dwStateMask"),
                  (["out"], POINTER(POINTER(IMMDeviceCollection)), "ppDevices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                  (["in"], c_int, "dataFlow"),
                  (["in"], c_int, "role"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        COMMETHOD([], HRESULT, "GetDevice",
                  (["in"], LPCWSTR, "pwstrId"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
        COMMETHOD([], HRESULT, "RegisterEndpointNotificationCallback",
                  (["in"], c_int, "pClient")),
        COMMETHOD([], HRESULT, "UnregisterEndpointNotificationCallback",
                  (["in"], c_int, "pClient")),
    )


class IPolicyConfig(IUnknown):
    _iid_ = IID_IPolicyConfig
    _methods_ = (
        COMMETHOD([], HRESULT, "GetMixFormat",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["out"], POINTER(c_int), "ppFormat")),
        COMMETHOD([], HRESULT, "GetDeviceFormat",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], BOOL, "bDefault"),
                  (["out"], POINTER(c_int), "ppFormat")),
        COMMETHOD([], HRESULT, "ResetDeviceFormat",
                  (["in"], LPCWSTR, "pwstrDeviceId")),
        COMMETHOD([], HRESULT, "SetDeviceFormat",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], c_int, "pEndpointFormat"),
                  (["in"], c_int, "mixFormat")),
        COMMETHOD([], HRESULT, "GetProcessingPeriod",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], BOOL, "bDefault"),
                  (["out"], POINTER(c_int), "pmftDefaultPeriod"),
                  (["out"], POINTER(c_int), "pmftMinimumPeriod")),
        COMMETHOD([], HRESULT, "SetProcessingPeriod",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], c_int, "pmftPeriod")),
        COMMETHOD([], HRESULT, "GetShareMode",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["out"], POINTER(c_int), "pMode")),
        COMMETHOD([], HRESULT, "SetShareMode",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], c_int, "mode")),
        COMMETHOD([], HRESULT, "GetPropertyValue",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], c_int, "key"),
                  (["out"], POINTER(c_int), "pv")),
        COMMETHOD([], HRESULT, "SetPropertyValue",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], c_int, "key"),
                  (["in"], c_int, "pv")),
        COMMETHOD([], HRESULT, "SetDefaultEndpoint",
                  (["in"], LPCWSTR, "wszDeviceId"),
                  (["in"], c_int, "role")),
        COMMETHOD([], HRESULT, "SetEndpointVisibility",
                  (["in"], LPCWSTR, "pwstrDeviceId"),
                  (["in"], BOOL, "bVisible")),
    )


@dataclass(frozen=True)
class RenderEndpoint:
    """One playback device Windows can make the default output."""
    device_id: str
    friendly_name: str


def _enumerator() -> IMMDeviceEnumerator:
    return CoCreateInstance(CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator,
                            clsctx=CLSCTX_ALL)


def _friendly_name(device: IMMDevice) -> str:
    store = device.OpenPropertyStore(STGM_READ)
    key = PROPERTYKEY()
    key.fmtid = PKEY_Device_FriendlyName
    key.pid = PKEY_FRIENDLY_PID
    value = store.GetValue(key)
    if value.vt == 31 and value.pwszVal:
        return str(value.pwszVal)
    return ""


def _device_id(device: IMMDevice) -> str:
    return str(device.GetId())


def list_render_endpoints() -> list[RenderEndpoint]:
    """Active playback endpoints, names as Windows Sound settings shows them."""
    enumerator = _enumerator()
    collection = enumerator.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE)
    count = int(collection.GetCount())
    out: list[RenderEndpoint] = []
    for index in range(count):
        device = collection.Item(index)
        out.append(RenderEndpoint(device_id=_device_id(device),
                                  friendly_name=_friendly_name(device)))
    return out


def get_default_render_id(role: int = 1) -> str | None:
    try:
        device = _enumerator().GetDefaultAudioEndpoint(eRender, int(role))
        return _device_id(device)
    except OSError:
        return None


def find_render_endpoint(name: str) -> RenderEndpoint | None:
    wanted = normalize_endpoint_name(name)
    if not wanted:
        return None
    for endpoint in list_render_endpoints():
        if normalize_endpoint_name(endpoint.friendly_name) == wanted:
            return endpoint
    for endpoint in list_render_endpoints():
        if wanted in normalize_endpoint_name(endpoint.friendly_name):
            return endpoint
    return None


def set_default_render(device_id: str) -> None:
    """Move console, multimedia and communications playback to device_id."""
    policy = CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig,
                              clsctx=CLSCTX_ALL)
    for role in E_ROLES:
        policy.SetDefaultEndpoint(device_id, role)


# ---------------------------------------------------------------------------
# Crash recovery
# ---------------------------------------------------------------------------

def _write_takeover_state(saved: list[tuple[int, str]]) -> None:
    """Record which devices to put back, before we change anything."""
    try:
        TAKEOVER_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = TAKEOVER_STATE_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps({"saved": [[r, d] for r, d in saved]}, indent=2),
                        encoding="utf-8")
        temp.replace(TAKEOVER_STATE_FILE)
    except OSError:
        # Losing the record is not worth refusing to run, but it does mean a
        # crash from here on would need the user to fix the default by hand.
        pass


def _clear_takeover_state() -> None:
    try:
        TAKEOVER_STATE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def recover_stale_takeover() -> str | None:
    """Undo a takeover that a previous run never cleaned up.

    Called once at startup. If the state file exists, the last session died
    holding the Windows default, so the machine has been playing audio into a
    silent device ever since. Put it back and say what happened, because the
    user deserves to know why their sound vanished."""
    if not TAKEOVER_STATE_FILE.exists():
        return None

    try:
        payload = json.loads(TAKEOVER_STATE_FILE.read_text(encoding="utf-8"))
        saved = [(int(role), str(device_id)) for role, device_id in payload.get("saved", [])]
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        _clear_takeover_state()
        return None

    _clear_takeover_state()
    if not saved:
        return None

    names = {e.device_id: e.friendly_name for e in list_render_endpoints()}
    try:
        policy = CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig,
                                  clsctx=CLSCTX_ALL)
        for role, device_id in saved:
            policy.SetDefaultEndpoint(device_id, role)
    except OSError as exc:
        return f"Could not restore the previous Windows output device: {exc}"

    restored = names.get(saved[-1][1], "the previous device")
    return (f"The last session closed without releasing the Windows output. "
            f"Default playback has been put back to '{restored}'.")


class DefaultSwitcher:
    """Take over the Windows default output for the life of an EQ session."""

    def __init__(self):
        self._saved: list[tuple[int, str]] | None = None
        self.active_name: str | None = None
        # Second line of defence. atexit covers a normal interpreter shutdown
        # and an unhandled exception; the state file above covers the cases
        # atexit cannot, such as a force-kill or a power loss.
        atexit.register(self.restore)

    @property
    def holding(self) -> bool:
        return self._saved is not None

    def take_over(self, render_name: str) -> str | None:
        """Point Windows at render_name. Returns an error string, or None."""
        target = find_render_endpoint(render_name)
        if target is None:
            return (f"Windows has no playback device named '{render_name}', so "
                    "the default output cannot be moved there.")

        saved: list[tuple[int, str]] = []
        for role in E_ROLES:
            current = get_default_render_id(role)
            if current:
                saved.append((role, current))

        # Already the default: nothing to take over, and nothing to restore.
        # Recording a takeover here would be wrong -- on the next launch we
        # would "restore" the machine to a state it was already in.
        if all(device_id == target.device_id for _, device_id in saved):
            self._saved = None
            self.active_name = target.friendly_name
            return None

        # Write the undo record BEFORE switching. If the process dies between
        # these two statements the worst case is a redundant restore; the other
        # order risks a takeover with no way back.
        _write_takeover_state(saved)
        try:
            set_default_render(target.device_id)
        except OSError as exc:
            _clear_takeover_state()
            return f"Windows refused to change the default output: {exc}"

        self._saved = saved
        self.active_name = target.friendly_name
        return None

    def restore(self) -> None:
        """Put the three roles back. Safe to call when nothing was taken over,
        and safe to call twice, which atexit makes likely."""
        saved = self._saved
        self._saved = None
        self.active_name = None
        if not saved:
            _clear_takeover_state()
            return
        try:
            policy = CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig,
                                      clsctx=CLSCTX_ALL)
            for role, device_id in saved:
                policy.SetDefaultEndpoint(device_id, role)
        except OSError:
            # Leave the state file in place: if we could not put the device back
            # now, the next launch must still try.
            return
        _clear_takeover_state()
