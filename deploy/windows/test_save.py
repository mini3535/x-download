"""Exercise the installed app's native file picker on a disposable Windows runner."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import time


def save_sample(process, destination: Path):
    if os.name != 'nt' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise RuntimeError('Only supported on a disposable Windows runner')
    if destination.exists() or not destination.parent.is_dir():
        raise RuntimeError('An empty test destination is required')

    # The system picker has native Edit and Button controls, even when the
    # runner's accessibility tree exposes only its folder view and search bar.
    user = c.WinDLL('user32')
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = (callback, w.LPARAM)
    user.EnumChildWindows.argtypes = (w.HWND, callback, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, c.POINTER(w.DWORD))
    user.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, c.c_int)
    user.GetDlgCtrlID.argtypes = (w.HWND,)
    user.SendMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPWSTR)
    user.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user.IsWindowEnabled.argtypes = (w.HWND,)

    def owned(parent=None):
        windows = []

        @callback
        def collect(handle, _):
            pid = w.DWORD()
            user.GetWindowThreadProcessId(handle, c.byref(pid))
            if pid.value == process.pid:
                windows.append(handle)
            return True

        if parent is None:
            user.EnumWindows(collect, 0)
        else:
            user.EnumChildWindows(parent, collect, 0)
        return windows

    def kind(handle):
        name = c.create_unicode_buffer(128)
        user.GetClassNameW(handle, name, len(name))
        return name.value

    def label(handle):
        text = c.create_unicode_buffer(1024)
        user.SendMessageW(handle, 0x000D, len(text), text)  # WM_GETTEXT
        return text.value

    deadline = time.monotonic() + 25
    detected = set()
    while time.monotonic() < deadline and process.poll() is None:
        for dialog in owned():
            if kind(dialog) != '#32770' or label(dialog) != '保存文件':
                continue
            children = owned(dialog)
            detected.update((kind(h), user.GetDlgCtrlID(h)) for h in children if kind(h) in ('Edit', 'Button'))
            edits = [h for h in children if kind(h) == 'Edit' and label(h).lower() in ('video.mp4', 'video')]
            buttons = [h for h in children if kind(h) == 'Button' and user.GetDlgCtrlID(h) == 1]
            if len(edits) != 1 or len(buttons) != 1 or not user.IsWindowEnabled(buttons[0]):
                continue
            # Wait until the picker finishes populating the suggested name.
            time.sleep(.8)
            if dialog not in owned() or edits[0] not in owned(dialog):
                continue
            # WM_SETTEXT changes the visible text but can leave IFileDialog's
            # selected name at the original suggestion. Deliver actual character
            # input only to the filename edit owned by this test process.
            edit = edits[0]
            def post(handle, message, param, value):
                if not user.PostMessageW(handle, message, param, value):
                    raise RuntimeError('Could not post to the test save dialog')

            post(dialog, 0x0028, edit, 1)  # WM_NEXTDLGCTL, focus the edit
            post(edit, 0x00B1, 0, -1)  # EM_SETSEL, select the suggestion
            for char in str(destination):
                post(edit, 0x0102, ord(char), 1)  # WM_CHAR
            end = time.monotonic() + 5
            while time.monotonic() < end and label(edit) != str(destination):
                time.sleep(.1)
            if label(edit) != str(destination) or destination.exists():
                raise RuntimeError('Unexpected save path')
            post(buttons[0], 0x00F5, 0, 0)  # BM_CLICK
            print('Entered the isolated destination and requested Save', flush=True)
            return
        time.sleep(.2)
    raise RuntimeError(f'No matching file dialog from the installed test app. Controls: {sorted(detected)}')
