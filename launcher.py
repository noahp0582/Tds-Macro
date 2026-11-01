"""Entry point for TDS Macro.exe (built by .github/workflows/build-exe.yml).

python launcher.py               open the macro
python launcher.py --self-test   open and close the window, import every library, exit 0 (build check)
"""

import sys
import traceback
import webbrowser
from pathlib import Path

TESSERACT_DEFAULT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
TESSERACT_DOWNLOAD = "https://github.com/UB-Mannheim/tesseract/wiki"


def tesseract_ok():
    """True when Tesseract OCR can run. Points pytesseract at the default install folder if needed."""
    try:
        import pytesseract

        if TESSERACT_DEFAULT.exists():
            pytesseract.pytesseract.tesseract_cmd = str(TESSERACT_DEFAULT)
        pytesseract.get_tesseract_version()
        return True
    except Exception:  # missing binary, missing module or a broken install all mean "not usable"
        return False


SELF_TEST_MODULES = ["cv2", "numpy", "pyautogui", "pydirectinput", "pytesseract", "requests",
                     "pynput.keyboard", "pynput.mouse", "PIL.ImageDraw", "PIL.ImageTk", "PIL.ImageEnhance",
                     "matplotlib.backends.backend_tkagg"]


def self_test_log(line):
    """The windowed exe has no console: the build prints this file instead."""
    from tds.config import ROOT

    with (ROOT / "self-test.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def check_text_reading():
    """Read real text with Windows' built-in reader, so a broken reader fails the exe build."""
    from PIL import Image, ImageDraw, ImageFont

    from tds import textread

    if textread.backend() != "windows":
        raise RuntimeError("Windows text reader (winocr) is not bundled in the exe")
    image = Image.new("RGB", (520, 120), "white")
    ImageDraw.Draw(image).text((20, 25), "Play Again", fill="black", font=ImageFont.load_default(size=56))
    words = textread.image_words(image)
    if textread.find_phrase(words, ["play again"]) is None:
        raise RuntimeError(f"Windows text reader read {words!r} instead of 'Play Again' "
                           f"(error: {textread.last_error!r})")
    self_test_log("text reading ok: " + " ".join(t for t, _ in words))


def self_test(app):
    """Fail the build if the exe is missing a library that is only imported later, at match time."""
    import importlib
    import os
    import threading

    def give_up():
        self_test_log("self-test timed out after 120 s")
        os._exit(2)

    timer = threading.Timer(120, give_up)
    timer.daemon = True  # an early failure must exit right away, not wait for this timer
    timer.start()  # never hang a build
    for name in SELF_TEST_MODULES:
        importlib.import_module(name)
    self_test_log("modules ok")
    if sys.platform == "win32":
        check_text_reading()
    app.open_all()  # a page that fails to build fails the exe build
    self_test_log("pages ok")
    app.after(1500, app.destroy)
    app.mainloop()
    self_test_log("self-test ok")
    print("self-test ok")
    os._exit(0)  # the give-up timer must not keep the process alive


def main():
    from tds import config

    config.STRATS.mkdir(exist_ok=True)
    config.TEMPLATES.mkdir(exist_ok=True)
    import gui

    app = gui.App()
    if "--self-test" in sys.argv:
        return self_test(app)
    if not app.tesseract and gui.messagebox.askyesno(
            "Text reading missing",
            "The macro finds buttons and reads waves by their text. Windows' built-in reader is not available "
            "here, so it needs Tesseract OCR.\n\nOpen the download page now?"):
        webbrowser.open(TESSERACT_DOWNLOAD)
    app.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        from tds.config import ROOT

        log = ROOT / "launcher-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        if "--self-test" in sys.argv:
            sys.exit(1)  # no dialog on a build machine: nobody can close it
        try:
            from tkinter import messagebox

            messagebox.showerror("TDS Macro could not start", f"{traceback.format_exc()[-1500:]}\n\nSaved to {log}")
        except Exception:
            print(traceback.format_exc(), file=sys.stderr)
        sys.exit(1)
