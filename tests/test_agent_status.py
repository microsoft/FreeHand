import base64
import io

from freehand.terminal_status import TerminalStatus, _encode_preview


def test_status_preview_is_short_and_safe():
    reply = "Готово: test=ok; ✅\n\x1b[31mDetails\x1b[0m\a\x9f\ud800 " + "x" * 200
    preview = base64.b64decode(_encode_preview(reply), validate=True).decode("utf-8")
    assert preview.startswith("Готово: test=ok; ✅ Details ? ")
    assert len(preview) <= 160 and preview.endswith("…")


def test_only_final_reply_is_reported_and_nothing_is_sent_after_close():
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    output = Terminal()
    status = TerminalStatus()
    status.open(output)
    status.start_turn()
    status.remember_reply("first")
    status.remember_reply("last")
    status.finish_turn()
    status.close()
    status.remember_reply("too late")
    status.finish_turn()

    assert output.getvalue().split("\x1b\\") == [
        "\x1b]7501;state=idle:app=freehand", "\x1b]7501;state=working:app=freehand",
        "\x1b]7501;state=done:app=freehand:msg=bGFzdA==", "\x1b]7501;state=clear:app=freehand", "",
    ]
