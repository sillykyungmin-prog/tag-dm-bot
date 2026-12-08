"""서버태그 알림 카드 - 대안 구성 3종 (B 배너형 / C 세로형 / D 미니멀형)."""
import io
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from card import (BG_BOTTOM, BG_TOP, CARD, FONT_BOLD, FONT_REG, KST, MUTED, S, THEMES,
                  WHITE, fit_text, font, placeholder_avatar, rounded_mask, sbox, sc, v_gradient)

SOFT = {"release": (255, 226, 230), "equip": (214, 248, 236)}


def _rr(img, box, radius, fill=None, outline=None, width=0):
    """반투명 가능한 둥근 사각형 (알파 합성)."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        sbox(box), radius=sc(radius), fill=fill, outline=outline, width=sc(width))
    return Image.alpha_composite(img, layer)


def _circles(img, circles):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for box, a in circles:
        d.ellipse(sbox(box), fill=(255, 255, 255, a))
    return Image.alpha_composite(img, layer)


def _avatar(img, cx, cy, r_out, r_in, ring, avatar_bytes, name):
    ImageDraw.Draw(img).ellipse(sbox((cx - r_out, cy - r_out, cx + r_out, cy + r_out)), fill=ring)
    try:
        av = Image.open(io.BytesIO(avatar_bytes)).convert("RGB") if avatar_bytes else None
    except Exception:
        av = None
    if av is None:
        av = placeholder_avatar(name, sc(r_in * 2))
    av = av.resize((sc(r_in * 2), sc(r_in * 2)), Image.LANCZOS)
    m = Image.new("L", av.size, 0)
    ImageDraw.Draw(m).ellipse((0, 0, av.size[0] - 1, av.size[1] - 1), fill=255)
    img.paste(av, (sc(cx - r_in), sc(cy - r_in)), m)


def _strike(d, xy, text, f, color, anchor="lm", width=3.5):
    bb = d.textbbox(xy, text, font=f, anchor=anchor)
    y = (bb[1] + bb[3]) // 2 + sc(2)
    d.line((bb[0] - sc(6), y, bb[2] + sc(6), y), fill=color, width=sc(width))


def _finish(img, w, h, radius):
    img.putalpha(ImageChops.multiply(img.getchannel("A"), rounded_mask(img.size, (0, 0, w, h), radius)))
    img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ───────────────────────── B. 배너형 (가로, 컬러 배경) ─────────────────────────
def banner(kind, name, username, uid, tag, avatar_bytes=None, when=None):
    t, soft = THEMES[kind], SOFT[kind]
    when = (when or datetime.now(KST)).astimezone(KST)
    w, h = 1000, 300
    size = (w * S, h * S)

    img = v_gradient(size, t["top"], t["bottom"]).convert("RGBA")
    img = _circles(img, [((690, -130, 1010, 190), 34), ((-90, 190, 170, 450), 28)])
    _avatar(img, 150, 150, 90, 78, (255, 255, 255), avatar_bytes, name)

    d = ImageDraw.Draw(img)
    pf = font(FONT_BOLD, 17)
    tw = d.textlength(t["title"], font=pf) / S
    img = _rr(img, (268, 38, 268 + tw + 36, 74), 18, fill=(255, 255, 255, 58))
    d = ImageDraw.Draw(img)
    d.text((sc(286), sc(56)), t["title"], font=pf, fill=WHITE, anchor="lm")

    n, nf = fit_text(d, name, FONT_BOLD, 44, 430)
    d.text((sc(268), sc(108)), n, font=nf, fill=WHITE, anchor="lm")
    d.text((sc(268), sc(148)), f"@{username}  ·  {uid}", font=font(FONT_REG, 17), fill=soft, anchor="lm")

    d.text((sc(268), sc(190)), "태그", font=font(FONT_REG, 17), fill=soft, anchor="lm")
    tt, tf = fit_text(d, tag, FONT_BOLD, 54, 430)
    d.text((sc(268), sc(236)), tt, font=tf, fill=WHITE, anchor="lm")
    if kind == "release":
        _strike(d, (sc(268), sc(236)), tt, tf, WHITE, width=4)

    img = _rr(img, (730, 46, 952, 254), 30, fill=(255, 255, 255, 46))
    d = ImageDraw.Draw(img)
    stf = font(FONT_BOLD, 20)
    sw = d.textlength(t["status"], font=stf) / S + 40
    img = _rr(img, (841 - sw / 2, 76, 841 + sw / 2, 122), 22, outline=WHITE, width=2.5)
    d = ImageDraw.Draw(img)
    d.text((sc(841), sc(99)), t["status"], font=stf, fill=WHITE, anchor="mm")
    d.text((sc(841), sc(163)), when.strftime("%Y.%m.%d"), font=font(FONT_REG, 19), fill=soft, anchor="mm")
    d.text((sc(841), sc(210)), when.strftime("%H : %M"), font=font(FONT_BOLD, 40), fill=WHITE, anchor="mm")
    return _finish(img, w, h, 40)


# ───────────────────────── C. 세로형 (모바일에 보기 좋은 카드) ─────────────────────────
def portrait(kind, name, username, uid, tag, avatar_bytes=None, when=None):
    t, soft = THEMES[kind], SOFT[kind]
    when = (when or datetime.now(KST)).astimezone(KST)
    w, h = 560, 720
    size = (w * S, h * S)

    img = v_gradient(size, BG_TOP, BG_BOTTOM).convert("RGBA")
    head = v_gradient((w * S, sc(250)), t["top"], t["bottom"]).convert("RGBA")
    head = _circles(head, [((330, -90, 600, 180), 34), ((-70, 120, 130, 320), 26)])
    img.paste(head, (0, 0))

    d = ImageDraw.Draw(img)
    d.text((sc(280), sc(62)), t["title"], font=font(FONT_BOLD, 26), fill=WHITE, anchor="mm")
    d.text((sc(280), sc(96)), "서버 태그 로그", font=font(FONT_REG, 16), fill=soft, anchor="mm")
    _avatar(img, 280, 238, 98, 84, t["ring"], avatar_bytes, name)

    d = ImageDraw.Draw(img)
    n, nf = fit_text(d, name, FONT_BOLD, 40, 460)
    d.text((sc(280), sc(378)), n, font=nf, fill=WHITE, anchor="mm")
    d.text((sc(280), sc(418)), f"@{username}", font=font(FONT_REG, 19), fill=MUTED, anchor="mm")
    d.text((sc(280), sc(446)), f"ID  {uid}", font=font(FONT_REG, 16), fill=MUTED, anchor="mm")

    d.rounded_rectangle(sbox((48, 478, 512, 604)), radius=sc(28), fill=CARD)
    d.text((sc(76), sc(508)), "태그", font=font(FONT_REG, 17), fill=MUTED, anchor="lm")
    tt, tf = fit_text(d, tag, FONT_BOLD, 54, 400)
    tcol = WHITE if kind == "equip" else (205, 208, 235)
    d.text((sc(280), sc(556)), tt, font=tf, fill=tcol, anchor="mm")
    if kind == "release":
        _strike(d, (sc(280), sc(556)), tt, tf, t["accent"], anchor="mm", width=4)

    d.rounded_rectangle(sbox((48, 620, 272, 696)), radius=sc(24), fill=CARD)
    d.rounded_rectangle(sbox((288, 620, 512, 696)), radius=sc(24), fill=CARD)
    stf = font(FONT_BOLD, 19)
    sw = d.textlength(t["status"], font=stf) / S + 36
    img = _rr(img, (160 - sw / 2, 640, 160 + sw / 2, 676), 18, outline=t["accent"], width=2.5)
    d = ImageDraw.Draw(img)
    d.text((sc(160), sc(658)), t["status"], font=stf, fill=WHITE, anchor="mm")
    d.text((sc(400), sc(643)), when.strftime("%Y.%m.%d"), font=font(FONT_REG, 15), fill=MUTED, anchor="mm")
    d.text((sc(400), sc(672)), when.strftime("%H : %M"), font=font(FONT_BOLD, 28), fill=WHITE, anchor="mm")
    return _finish(img, w, h, 44)


# ───────────────────────── D. 미니멀형 (한 줄 알림) ─────────────────────────
def minimal(kind, name, username, uid, tag, avatar_bytes=None, when=None):
    t = THEMES[kind]
    when = (when or datetime.now(KST)).astimezone(KST)
    w, h = 900, 190
    size = (w * S, h * S)

    img = Image.new("RGBA", size, (36, 39, 58, 255))
    ImageDraw.Draw(img).rectangle(sbox((0, 0, 10, h)), fill=t["accent"])
    _avatar(img, 106, 95, 58, 52, t["accent"], avatar_bytes, name)

    d = ImageDraw.Draw(img)
    n, nf = fit_text(d, name, FONT_BOLD, 30, 330)
    d.text((sc(188), sc(66)), n, font=nf, fill=WHITE, anchor="lm")
    x = 188 + d.textlength(n, font=nf) / S + 14
    d.text((sc(x), sc(68)), f"@{username}", font=font(FONT_REG, 17), fill=MUTED, anchor="lm")

    lf = font(FONT_REG, 20)
    label = "서버 태그를 장착했어요" if kind == "equip" else "서버 태그를 해제했어요"
    d.text((sc(188), sc(124)), "서버 태그", font=lf, fill=MUTED, anchor="lm")
    cx = 188 + d.textlength("서버 태그", font=lf) / S + 14
    cf = font(FONT_BOLD, 22)
    cw = d.textlength(tag, font=cf) / S + 30
    d.rounded_rectangle(sbox((cx, 104, cx + cw, 144)), radius=sc(12), fill=CARD)
    d.text((sc(cx + cw / 2), sc(124)), tag, font=cf, fill=WHITE, anchor="mm")
    if kind == "release":
        _strike(d, (sc(cx + cw / 2), sc(124)), tag, cf, t["accent"], anchor="mm", width=3)
    d.text((sc(cx + cw + 14), sc(124)), "해제" if kind == "release" else "장착",
           font=lf, fill=MUTED, anchor="lm")

    stf = font(FONT_BOLD, 18)
    sw = d.textlength(t["status"], font=stf) / S + 34
    img = _rr(img, (860 - sw, 44, 860, 84), 20, outline=t["accent"], width=2.5)
    d = ImageDraw.Draw(img)
    d.text((sc(860 - sw / 2), sc(64)), t["status"], font=stf, fill=WHITE, anchor="mm")
    d.text((sc(860), sc(138)), when.strftime("%Y.%m.%d  %H:%M"), font=font(FONT_REG, 17),
           fill=MUTED, anchor="rm")
    return _finish(img, w, h, 28)


if __name__ == "__main__":
    for fn in (banner, portrait, minimal):
        for kind in ("release", "equip"):
            data = fn(kind, "씩씩귤", "gyul0049_77894", 1461393975817539833, "흑야")
            Path(f"sample_{fn.__name__}_{kind}.png").write_bytes(data)
    print("done")
