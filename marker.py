"""Original player fallback circles and native-avatar labels."""
import hashlib

# A tiny generic 3x5 alphanumeric font for the 240x160 overlay.
FONT=dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_",(
 "010101111101101","110101110101110","011100100100011","110101101101110",
 "111100110100111","111100110100100","011100101101011","101101111101101",
 "111010010010111","001001001101010","101101110101101","100100100100111",
 "101111111101101","101111111111101","010101101101010","110101110100100",
 "010101101111011","110101110101101","011100010001110","111010010010010",
 "101101101101111","101101101101010","101101111111101","101101010101101",
 "101101010010010","111001010100111","111101101101111","010110010010111",
 "110001010100111","110001010001110","101101111001001","111100110001110",
 "011100110101010","111001010010010","010101010101010","010101011001110",
 "000000000000111")))

def draw_marker(rect,x,y,name,facing,moving,name_only=False):
    if name_only:
        draw_name(rect,x,y,name,y-28)
        return
    # Native sprite unavailable: show a small, colored position marker
    # rather than a second character sprite. The projected feet stay anchored.
    shades=((91,223,209),(241,178,94),(188,164,255),(115,198,255),(249,142,175))
    tint=shades[hashlib.sha256(name.casefold().encode()).digest()[0]%len(shades)]
    edge=(14,24,40)
    for dy,width in enumerate((3,5,7,7,7,5,3)):
        rect(x-width//2,y-6+dy,width,1,edge)
    for dy,width in enumerate((3,5,5,5,3)):
        rect(x-width//2,y-5+dy,width,1,tint)
    draw_name(rect,x,y,name,y-7)

def draw_name(rect,x,y,name,top):
    edge=(14,24,40)
    label=name.upper()[:24]
    width=len(label)*4+2
    left=max(1,min(239-width,x-width//2))
    ly=top-8 if top>=9 else y+3
    if ly+7>160:
        return
    rect(left,ly,width,7,edge)
    for i,c in enumerate(label):
        glyph=FONT.get(c,"000000000000000")
        for j,bit in enumerate(glyph):
            if bit=="1":
                rect(left+1+i*4+j%3,ly+1+j//3,1,1,(245,248,255))
