"""Load ShaDis's original 480x320 chat artwork from assets/ChatWindow.webp."""
from functools import lru_cache
from pathlib import Path

ATLAS = Path(__file__).resolve().parent / "assets" / "ChatWindow.png"
W, H = 480, 320

# Coordinates are in the supplied 607 x 718 transparent sprite sheet.
REGIONS = {
    "base": (28, 9, 508, 329),
    "history": (28, 339, 508, 593),
    "input": (28, 659, 508, 699),
    "tab_active": (522, 12, 598, 37),
    "tab_inactive": (522, 40, 598, 65),
    "settings": (551, 71, 572, 90),
    "close": (576, 71, 597, 89),
    "scroll": (570, 100, 578, 113),
    "global": (47, 613, 124, 632),
    "pm": (35, 636, 141, 655),
    "send": (462, 630, 485, 652),
}


class ChatSkin:
    def __init__(self, path):
        from PIL import Image
        with Image.open(path) as source:
            atlas = source.convert("RGBA")
        if atlas.size != (607, 718):
            raise ValueError("Expected ChatWindow.webp at its original 607x718 size.")
        sprites = {name: atlas.crop(box) for name, box in REGIONS.items()}
        self.base = sprites["base"].tobytes()
        self.frames = {}
        for active in ("global", "pm", "system", "blocks"):
            screen = sprites["base"].copy()
            screen.alpha_composite(sprites["history"], (0, 27))
            screen.alpha_composite(sprites["input"], (0, 280))
            for index, tab in enumerate(("global", "pm", "system")):
                screen.alpha_composite(sprites["tab_active" if active == tab else "tab_inactive"],
                                       (index * 76, 2))
            screen.alpha_composite(sprites["settings"], (436, 3))
            screen.alpha_composite(sprites["close"], (458, 3))
            self.frames[active] = screen.tobytes()
        self.sprites = {name: (im.width, im.height, im.tobytes())
                        for name, im in sprites.items()
                        if name in ("global", "pm", "send", "scroll", "close")}
        # Reuse the original art at different window sizes while preserving
        # the pixel borders, corners, and nearest-neighbour edges.
        self.boxes = {
            "panel": sprites["history"],
            "header": sprites["base"].crop((0, 0, 480, 29)),
            "primary": sprites["tab_active"],
            "secondary": sprites["tab_inactive"],
        }

    @lru_cache(maxsize=32)
    def box(self, name, width, height):
        from PIL import Image
        source = self.boxes[name]
        sw, sh = source.size
        edge = 4
        # Nine-slice resizing: only stretch the center and straight edges.
        sx = (0, edge, sw-edge, sw)
        sy = (0, edge, sh-edge, sh)
        dx = (0, edge, width-edge, width)
        dy = (0, edge, height-edge, height)
        out = Image.new("RGBA", (width, height))
        for row in range(3):
            for col in range(3):
                part = source.crop((sx[col], sy[row], sx[col+1], sy[row+1]))
                size = (dx[col+1]-dx[col], dy[row+1]-dy[row])
                if part.size != size:
                    part = part.resize(size, Image.Resampling.NEAREST)
                out.paste(part, (dx[col], dy[row]))
        return width, height, out.tobytes()

    def draw_box(self, canvas, name, rect):
        x, y, width, height = rect
        self.blit(canvas, self.box(name, width, height), x, y)

    def draw(self, canvas, name, x, y):
        self.blit(canvas, self.sprites[name], x, y)

    @staticmethod
    def blit(canvas, sprite, x, y):
        width, height, pixels = sprite
        dest = canvas.pixels
        # These small transparent sprite regions are composited over the window.
        for dy in range(height):
            if not 0 <= y+dy < H:
                continue
            for dx in range(width):
                if not 0 <= x+dx < W:
                    continue
                src = (dy*width+dx)*4
                alpha = pixels[src+3]
                if not alpha:
                    continue
                pos = ((y+dy)*W+x+dx)*4
                if alpha == 255:
                    dest[pos:pos+4] = pixels[src:src+4]
                else:
                    for k in range(3):
                        dest[pos+k] = (pixels[src+k]*alpha + dest[pos+k]*(255-alpha)+127)//255
                    dest[pos+3] = 255


@lru_cache(maxsize=1)
def get_skin():
    try:
        return ChatSkin(ATLAS)
    except (ImportError, OSError, ValueError) as exc:
        print("Chat artwork unavailable; using built-in UI:", exc, flush=True)
        return None
