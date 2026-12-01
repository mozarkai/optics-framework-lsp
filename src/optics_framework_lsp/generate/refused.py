# Keywords no target can write, with why. A target adds its own reasons beside these.

NO_NATIVE_FORM: dict[str, str] = {
    "assert text": "waits until the text matches, which a script that reads the text once does not",
    "execute main script": "runs JavaScript in an Electron app's main process; nothing to translate",
    "get window titles": "lists the windows of a desktop app or the tabs of a browser, which a phone test has none of",
    "switch window": "moves to another window of a desktop app or tab of a browser, which a phone test has none of",
    "close window": "closes a window of a desktop app or a tab of a browser, which a phone test has none of",
    "handle dialogs": "answers a browser's alert, confirm and prompt dialogs through Playwright",
    "get dialog message": "reads a browser dialog's message through Playwright",
    "upload file": "gives files to a browser file chooser, which a native test does not have",
    "wait for download": "waits for a browser download, which a native test does not have",
}
