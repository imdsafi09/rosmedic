"""Make docs/demo.gif from a real run, so the picture always shows what rosmedic really prints.

    python3 tools/demo_gif.py record demo.json WORKSPACE      # on Ubuntu, in a shell with ROS 2 and the workspace loaded
    python3 tools/demo_gif.py render demo.json docs/demo.gif  # needs Pillow; FONT=path of a monospaced font

The recording keeps the true output and the true times; only the name of the computer is replaced.
The rendering shortens long waits and leaves out what follows the Ctrl-C that ends the first launch.
"""
import json
import os
import re
import sys
import time

COLS, ROWS = 100, 30
SCENES = [
    ("timeout -s INT 4 ros2 launch robo_bringup bringup.launch.py", ""),
    ("rosmedic fix --for 5 -- ros2 launch robo_bringup bringup.launch.py", "[y/N]"),
]


def record(out, workspace):
    import fcntl
    import pty
    import select
    import socket
    import struct
    import termios
    scenes = []
    for command, ask in SCENES:
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(workspace)
            os.environ.update(TERM="xterm-256color", COLUMNS=str(COLS), LINES=str(ROWS))
            os.execvp("bash", ["bash", "-c", "sleep 0.3; " + command])
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        start, parts, seen = time.time(), [], ""
        while True:
            ready, _, _ = select.select([fd], [], [], 60)
            try:
                data = os.read(fd, 65536) if ready else b""
            except OSError:
                data = b""
            if not data:
                break
            text = data.decode("utf-8", "replace").replace(f"-{socket.gethostname()}-", "-robot-")
            parts.append([round(time.time() - start, 2), text])
            seen += text
            if ask and ask in seen:
                seen = ""
                time.sleep(0.5)
                parts.append([round(time.time() - start, 2), "\0"])  # here the user answers
                os.write(fd, b"y\n")
        _, status = os.waitpid(pid, 0)
        scenes.append({"command": command, "exit": os.waitstatus_to_exitcode(status), "parts": parts})
    json.dump(scenes, open(out, "w"), indent=1)


BACK, TEXT, FAINT, BAR = (24, 26, 31), (214, 218, 224), (128, 135, 146), (44, 49, 59)
COLOURS = {31: (255, 107, 107), 32: (110, 214, 130), 33: (240, 196, 90), 34: (110, 170, 255), 35: (214, 140, 240), 36: (100, 210, 215)}
CAPTIONS = [
    "1  A ROS 2 launch fails. The reason is buried in the log.",
    "2  rosmedic runs it, finds the first cause and shows the fix.",
    "3  It builds and runs the same command again to prove the fix.",
]


class Screen:
    """As much of a terminal as rosmedic and ros2 use: colours, line breaks, wrapping, scrolling."""

    def __init__(self):
        self.rows, self.style = [[]], (TEXT, False)

    def write(self, text):
        for part in re.split(r"(\x1b\[[\d;]*m|\r|\n)", text):
            if part == "\n":
                self.rows.append([])
            elif part.startswith("\x1b["):
                for code in [int(c or 0) for c in part[2:-1].split(";")]:
                    colour, bold = self.style
                    self.style = ((TEXT, False) if code == 0 else (colour, True) if code == 1 else (FAINT, bold) if code == 2
                                  else (COLOURS.get(code, colour), bold))
            elif part != "\r":
                for char in part:
                    if len(self.rows[-1]) == COLS:
                        self.rows.append([])
                    self.rows[-1].append((char, *self.style))


def render(recording, out):
    from PIL import Image, ImageDraw, ImageFont
    path = os.environ.get("FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
    size = 13
    plain, bold = ImageFont.truetype(path, size), ImageFont.truetype(path.replace(".ttf", "-Bold.ttf"), size)
    wide, high, edge, bar = round(plain.getlength("M")), size + 4, 10, 30
    canvas = (COLS * wide + 2 * edge, ROWS * high + 2 * edge + bar)
    shades = [tuple(round(b + (c - b) * k / 3) for b, c in zip(ground, colour))
              for ground, inks in ((BACK, [TEXT, FAINT, *COLOURS.values()]), (BAR, [TEXT])) for colour in inks for k in range(4)]
    palette = Image.new("P", (1, 1))
    palette.putpalette([v for colour in shades for v in colour])
    frames, times = [], []

    def show(screen, caption, seconds, cursor=True):
        image = Image.new("RGB", canvas, BACK)
        draw = ImageDraw.Draw(image)
        rows = screen.rows[-ROWS:]
        for y, row in enumerate(rows):
            for x, (char, colour, heavy) in enumerate(row):
                if char != " ":
                    draw.text((edge + x * wide, edge + y * high), char, colour, bold if heavy else plain)
        if cursor:
            x, y = edge + min(len(rows[-1]), COLS - 1) * wide, edge + (len(rows) - 1) * high
            draw.rectangle((x, y + 1, x + wide - 1, y + high - 2), TEXT)
        draw.rectangle((0, canvas[1] - bar, *canvas), BAR)
        draw.text((edge, canvas[1] - bar + 7), CAPTIONS[caption], TEXT, bold)
        frames.append(image.quantize(palette=palette, dither=Image.Dither.NONE))
        times.append(round(seconds * 1000))

    for number, scene in enumerate(json.load(open(recording, encoding="utf-8"))):
        screen, caption = Screen(), number
        command = re.sub(r"^timeout -s INT \d+ ", "", scene["command"])  # stands for the user pressing Ctrl-C
        screen.write("\x1b[32;1m~/ws$\x1b[0m ")
        show(screen, caption, 0.6)
        for i in range(0, len(command), 9):
            screen.write(command[i:i + 9])
            show(screen, caption, 0.18)
        screen.write("\n")
        last = 0.0
        for when, text in scene["parts"]:
            if "user interrupted" in text:
                break
            show(screen, caption, min(max(when - last, 0.05), 1.2))  # long waits are shortened
            last = when
            if text == "\0":
                times[-1] = 6500  # time to read the cause and the change
                caption = 2
            else:
                screen.write(text)
        show(screen, caption, 4.0 if number == 0 else 5.0)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=times, loop=0, optimize=True, disposal=1)
    print(f"{len(frames)} frames, {sum(times) / 1000:.1f} s, {canvas[0]}x{canvas[1]}, {os.path.getsize(out) / 1024:.0f} KB")


if __name__ == "__main__":
    record(*sys.argv[2:4]) if sys.argv[1] == "record" else render(*sys.argv[2:4])
