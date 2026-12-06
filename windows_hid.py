"""Direct Windows HID transport for Gigabyte Realtek OSD Sidekick commands.

Uses SetupAPI + HID.DLL only; no hidapi/native Python wheels are required.
The implementation mirrors the Sidekick call chain to HidD_SetOutputReport.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from gigabyte_upload_protocol import build_hid_output_report

VID = 0x0BDA
PID = 0x1100

DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
HIDP_STATUS_SUCCESS = 0x00110000


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


@dataclass(frozen=True)
class HIDDeviceInfo:
    path: str
    vendor_id: int
    product_id: int
    input_report_length: int
    output_report_length: int
    feature_report_length: int


def _require_windows() -> None:
    if __import__("os").name != "nt":
        raise OSError("Direct Gigabyte HID upload is available on Windows only.")


def _windows_apis():
    _require_windows()
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    hid = ctypes.WinDLL("hid", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
    hid.HidD_GetHidGuid.restype = None
    hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
    hid.HidD_GetAttributes.restype = ctypes.c_ubyte
    hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidD_GetPreparsedData.restype = ctypes.c_ubyte
    hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hid.HidD_FreePreparsedData.restype = ctypes.c_ubyte
    hid.HidD_SetOutputReport.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_ubyte),
        wintypes.ULONG,
    ]
    hid.HidD_SetOutputReport.restype = ctypes.c_ubyte
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
    hid.HidP_GetCaps.restype = wintypes.LONG

    setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD
    ]
    setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
        wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
    ]
    setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return setupapi, hid, kernel32


def enumerate_gigabyte_devices() -> list[HIDDeviceInfo]:
    """Enumerate Realtek HID interfaces with VID_0BDA and PID_1100."""
    setupapi, hid, kernel32 = _windows_apis()
    guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))

    info_set = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None,
        DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if info_set == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())

    found: list[HIDDeviceInfo] = []
    try:
        index = 0
        while True:
            interface = SP_DEVICE_INTERFACE_DATA()
            interface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            ok = setupapi.SetupDiEnumDeviceInterfaces(
                info_set, None, ctypes.byref(guid), index, ctypes.byref(interface)
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == 259:  # ERROR_NO_MORE_ITEMS
                    break
                raise ctypes.WinError(err)

            required = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                info_set, ctypes.byref(interface), None, 0,
                ctypes.byref(required), None
            )
            if not required.value:
                index += 1
                continue

            detail = ctypes.create_string_buffer(required.value)
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize differs by process bitness.
            ctypes.cast(detail, ctypes.POINTER(wintypes.DWORD))[0] = (
                8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            )
            ok = setupapi.SetupDiGetDeviceInterfaceDetailW(
                info_set, ctypes.byref(interface), detail, required.value,
                ctypes.byref(required), None
            )
            if not ok:
                index += 1
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)

            handle = kernel32.CreateFileW(
                path,
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED,
                None,
            )
            if handle == INVALID_HANDLE_VALUE:
                index += 1
                continue

            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
                if not hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
                    index += 1
                    continue
                if attrs.VendorID != VID or attrs.ProductID != PID:
                    index += 1
                    continue

                preparsed = ctypes.c_void_p()
                if not hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
                    index += 1
                    continue
                try:
                    caps = HIDP_CAPS()
                    status = hid.HidP_GetCaps(preparsed, ctypes.byref(caps))
                    if status != HIDP_STATUS_SUCCESS:
                        index += 1
                        continue
                    found.append(
                        HIDDeviceInfo(
                            path=path,
                            vendor_id=attrs.VendorID,
                            product_id=attrs.ProductID,
                            input_report_length=caps.InputReportByteLength,
                            output_report_length=caps.OutputReportByteLength,
                            feature_report_length=caps.FeatureReportByteLength,
                        )
                    )
                finally:
                    hid.HidD_FreePreparsedData(preparsed)
            finally:
                kernel32.CloseHandle(handle)

            index += 1
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(info_set)

    return found


class GigabyteHIDDevice:
    """Open one matching Realtek HID interface and send Sidekick I2C payloads."""

    def __init__(self, info: HIDDeviceInfo):
        self.info = info
        self._setupapi, self._hid, self._kernel32 = _windows_apis()
        self._handle = None
        self._open_handle()

        if info.output_report_length < 65 + 40:
            self.close()
            raise OSError(
                "The matching HID interface reports an output length of "
                f"{info.output_report_length} bytes; Sidekick's 40-byte upload "
                "packet needs at least 105 bytes."
            )

    def _open_handle(self) -> None:
        handle = self._kernel32.CreateFileW(
            self.info.path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle

    def _reopen_handle(self) -> None:
        self.close()
        self._open_handle()

    @classmethod
    def open_first(cls) -> "GigabyteHIDDevice":
        devices = enumerate_gigabyte_devices()
        usable = [d for d in devices if d.output_report_length >= 105]
        usable.sort(key=lambda device: device.output_report_length, reverse=True)
        if not usable:
            details = ", ".join(
                f"output={d.output_report_length}" for d in devices
            ) or "no matching VID_0BDA&PID_1100 HID interface found"
            raise OSError(
                "Could not find a usable Gigabyte Realtek HID interface "
                f"(VID_0BDA, PID_1100; {details})."
            )
        return cls(usable[0])

    def send_i2c(self, payload: bytes) -> None:
        """Send one Sidekick payload, reopening/retrying once like Sidekick."""
        if not self._handle or self._handle == INVALID_HANDLE_VALUE:
            raise OSError("The Gigabyte HID device is not open.")
        report = build_hid_output_report(payload, self.info.output_report_length)
        buf = (ctypes.c_ubyte * len(report)).from_buffer_copy(report)

        first_error = None
        for attempt in (1, 2):
            ok = self._hid.HidD_SetOutputReport(self._handle, buf, len(report))
            if ok:
                return
            error = ctypes.get_last_error()
            if attempt == 1:
                first_error = error
                try:
                    self._reopen_handle()
                except OSError as reopen_error:
                    raise OSError(
                        f"HidD_SetOutputReport failed (Windows error {first_error}); "
                        f"reopening the Sidekick HID interface also failed: {reopen_error}"
                    ) from reopen_error
                continue
            raise OSError(
                f"HidD_SetOutputReport failed twice for the {len(payload)}-byte "
                f"Sidekick payload (Windows errors {first_error}, {error})."
            )

    def close(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle and handle != INVALID_HANDLE_VALUE:
            self._kernel32.CloseHandle(handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
