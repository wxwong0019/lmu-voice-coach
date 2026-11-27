"""The Mark hotkey thread starts, and a wheel button marks once per press."""

from lmu_voice_coach.markers import GlobalKeyWatcher, WheelBinder


def test_mark_hotkey_thread_starts():
    watcher = GlobalKeyWatcher(lambda: None)
    watcher.start("F9")
    assert watcher.started.is_set()
    assert watcher._thread is not None and watcher._thread.is_alive()
    watcher.stop()


def test_wheel_button_marks_once_until_it_is_released():
    calls: list[int] = []
    binder = WheelBinder()
    binder.configure("11:22", "Moza R3", 3)
    held = [("11:22", "Moza R3", 3)]
    binder.note(held, 1.0, lambda: calls.append(1))
    binder.note(held, 1.2, lambda: calls.append(1))
    binder.note([], 1.3, lambda: calls.append(1))
    binder.note(held, 1.8, lambda: calls.append(1))
    assert calls == [1, 1]


def test_binding_ignores_buttons_already_held():
    binder = WheelBinder()
    already = [("11:22", "Moza R3", 0)]
    binder.arm(5.0, already)
    assert binder.note(already, 5.1, lambda: None) == "Press a wheel button…"
    assert binder.note([("11:22", "Moza R3", 4)], 5.2, lambda: None) == "Moza R3 button 5"
    assert binder.button == 4
    assert binder.device_id == "11:22"
