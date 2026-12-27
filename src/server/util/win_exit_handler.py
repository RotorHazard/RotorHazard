# Handling for the Windows notices sent when the server is about to be ended (user sign-out, system shutdown,
#  or console window closed)

import ctypes
from ctypes import wintypes
import gevent
import gevent.monkey

CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6

WM_ENDSESSION = 0x0016
ENDSESSION_LOGOFF = 0x80000000

WINDOW_CLASS_NAME = 'RotorHazardServerSession'
SHUTDOWN_WAIT_MS = 5000  # time for server to shut down (Windows ends the process at about this time)

LRESULT = ctypes.c_ssize_t
CONSOLE_HANDLER_TYPE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
WINDOW_PROC_TYPE = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT),
                ('lpfnWndProc', WINDOW_PROC_TYPE),
                ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int),
                ('hInstance', wintypes.HINSTANCE),
                ('hIcon', wintypes.HANDLE),
                ('hCursor', wintypes.HANDLE),
                ('hbrBackground', wintypes.HANDLE),
                ('lpszMenuName', wintypes.LPCWSTR),
                ('lpszClassName', wintypes.LPCWSTR)]

class WinExitHandler:
    '''Calls the given function (in a greenlet, with text describing the reason) when Windows is about to end the server'''

    def __init__(self, shutdown_fn):
        self.shutdown_fn = shutdown_fn
        self.ending_flag = False  # set when a notice was received
        self.loop = gevent.get_hub().loop
        self.kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self.kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel32.SetConsoleCtrlHandler.argtypes = [CONSOLE_HANDLER_TYPE, wintypes.BOOL]
        self.user32.DefWindowProcW.restype = LRESULT
        self.user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user32.CreateWindowExW.restype = wintypes.HWND
        self.user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        self.user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        self.user32.DispatchMessageW.restype = LRESULT
        self.user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        # references are kept because Windows uses these functions
        self.console_handler = CONSOLE_HANDLER_TYPE(self._on_console_event)
        self.window_proc = WINDOW_PROC_TYPE(self._on_window_message)

    def start(self):
        '''Starts receiving notices'''
        self.kernel32.SetConsoleCtrlHandler(self.console_handler, True)
        # real thread is used because waiting for window messages would block the server
        gevent.monkey.get_original('_thread', 'start_new_thread')(self._run_window, ())

    # Requests server shutdown and waits; the process ends during the wait (called from non-gevent threads)
    def _shut_down_and_wait(self, reason_str):
        if not self.ending_flag:
            self.ending_flag = True
            self.loop.run_callback_threadsafe(gevent.spawn, self.shutdown_fn, reason_str)
        self.kernel32.Sleep(SHUTDOWN_WAIT_MS)

    def _on_console_event(self, event):
        if event == CTRL_CLOSE_EVENT:
            self._shut_down_and_wait("console window closed")
        elif event == CTRL_LOGOFF_EVENT:
            self._shut_down_and_wait("user sign-out")
        elif event == CTRL_SHUTDOWN_EVENT:
            self._shut_down_and_wait("system shutdown")
        else:
            return False  # let Ctrl-C be handled via signal
        return True

    def _on_window_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_ENDSESSION:
            if wparam:  # (zero if sign-out or shutdown was canceled)
                self._shut_down_and_wait("user sign-out" if lparam & ENDSESSION_LOGOFF else "system shutdown")
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # Creates hidden window and handles its messages; console handler is not sent sign-out and system-shutdown
    #  notices when 'user32.dll' is loaded
    def _run_window(self):
        instance = self.kernel32.GetModuleHandleW(None)
        window_class = WNDCLASSW(lpfnWndProc=self.window_proc, hInstance=instance, lpszClassName=WINDOW_CLASS_NAME)
        self.user32.RegisterClassW(ctypes.byref(window_class))
        if self.user32.CreateWindowExW(0, WINDOW_CLASS_NAME, WINDOW_CLASS_NAME, 0, 0, 0, 0, 0, None, None, instance, None):
            msg = wintypes.MSG()
            while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self.user32.DispatchMessageW(ctypes.byref(msg))
