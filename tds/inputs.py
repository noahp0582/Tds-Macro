"""Mouse and keyboard. pydirectinput sends scan codes, which Roblox needs for held keys like WASD."""

import time


def _di():
    import pydirectinput

    pydirectinput.PAUSE = 0
    return pydirectinput


def click(x, y, button="left"):
    di = _di()
    di.moveTo(int(x), int(y))
    time.sleep(0.03)
    di.click(button=button)


def move(x, y):
    _di().moveTo(int(x), int(y))


def press(key):
    _di().press(key)


def hold(key, ms):
    di = _di()
    di.keyDown(key)
    try:
        time.sleep(ms / 1000)
    finally:
        di.keyUp(key)


def write(text):
    import pyautogui

    pyautogui.write(text, interval=0.03)


def scroll(amount):
    import pyautogui

    pyautogui.scroll(amount)


DRAG_STEPS = 10


def right_drag(x, y, dy):
    """Hold right mouse and drag down: tilts the Roblox camera to look straight down. The camera stops
    at straight down, so dragging further than needed is safe."""
    di = _di()
    di.moveTo(int(x), int(y))
    di.mouseDown(button="right")
    try:
        time.sleep(0.05)
        for _ in range(DRAG_STEPS):  # small moves: Roblox can drop part of one big jump
            di.moveRel(0, int(dy / DRAG_STEPS), relative=True)
            time.sleep(0.02)
        time.sleep(0.05)
    finally:
        di.mouseUp(button="right")


def mouse_position():
    import pyautogui

    return pyautogui.position()
