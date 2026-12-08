"""서버태그 장착/해제 알림 카드 이미지 생성 (Pillow)."""
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).parent / "fonts"
FONT_BOLD = FONT_DIR / "NotoSansKR-Bold.otf"
FONT_REG = FONT_DIR / "NotoSansKR-Regular.otf"

KST = timezone(timedelta(hours=9))
W, H = 1100, 420
S = 2  # 슈퍼샘플링 배율 (부드러운 가장자리)

BG_TOP, BG_BOTTOM = (43, 48, 92), (31, 35, 70)
CARD = (44, 50, 98)
MUTED = (139, 144, 200)
WHITE = (255, 255, 255)

THEMES = {
    "release": dict(
        top=(255, 112, 126), bottom=(235, 68, 84), ring=(255, 150, 160),
        accent=(255, 107, 120), title="서버 태그 해제", badge="해제", status="해제됨",
    ),
    "equip": dict(
        top=(52, 211, 153), bottom=(14, 150, 112), ring=(150, 240, 205),
        accent=(52, 211, 153), title="서버 태그 장착", badge="장착", status="장착됨",
    ),
}


def sc(v):
    return int(round(v * S))


def sbox(b):
    return tuple(sc(x) for x in b)


def font(path, size):
    return ImageFont.truetype(str(path), sc(size))


def v_gradient(size, top, bottom):
    mask = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), mask)


def rounded_mask(size, box, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle(sbox(box), radius=sc(radius), fill=255)
    return m


def fit_text(draw, text, path, size, max_width):
    """max_width 안에 들어가도록 글자 크기를 줄이고, 그래도 넘치면 말줄임."""
    while size > 22:
        f = font(path, size)
        if draw.textlength(text, font=f) <= sc(max_width):
            return text, f
        size -= 2
    f = font(path, size)
    while text and draw.textlength(text + "…", font=f) > sc(max_width):
        text = text[:-1]
    return text + "…", f


def placeholder_avatar(initial: str, size: int) -> Image.Image:
    img = v_gradient((size, size), (214, 178, 128), (176, 132, 86))
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(str(FONT_BOLD), int(size * 0.5))
    d.text((size / 2, size / 2), (initial or "?")[:1], font=f, fill=WHITE, anchor="mm")
    return img


def render_card(
    kind: str,
    display_name: str,
    username: str,
    user_id: int | str,
    tag: str,
    avatar_bytes: bytes | None = None,
    when: datetime | None = None,
) -> bytes:
    """kind: 'equip' 또는 'release'. PNG 바이트를 반환."""
    t = THEMES[kind]
    when = (when or datetime.now(KST)).astimezone(KST)
    size = (W * S, H * S)

    # ---------- 배경 ----------
    img = v_gradient(size, BG_TOP, BG_BOTTOM).convert("RGBA")
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(sbox((-120, -140, 300, 240)), fill=t["accent"] + (70,))
    img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(sc(70))))

    # ---------- 왼쪽 패널 ----------
    panel_box = (34, 34, 334, 386)
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        sbox((54, 70, 314, 410)), radius=sc(40), fill=t["accent"] + (95,)
    )
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(sc(26))))

    panel = v_gradient(size, t["top"], t["bottom"]).convert("RGBA")
    deco = Image.new("RGBA", size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    dd.ellipse(sbox((205, -60, 405, 140)), fill=(255, 255, 255, 38))
    dd.ellipse(sbox((-30, 262, 120, 412)), fill=(255, 255, 255, 30))
    panel = Image.alpha_composite(panel, deco)
    pmask = rounded_mask(size, panel_box, 36)
    img.paste(panel, (0, 0), pmask)

    draw = ImageDraw.Draw(img)

    # 아바타 (링 + 원형 크롭)
    cx, cy, r_out, r_in = 184, 158, 82, 68
    draw.ellipse(sbox((cx - r_out, cy - r_out, cx + r_out, cy + r_out)), fill=t["ring"])
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:
            av = placeholder_avatar(display_name, sc(r_in * 2))
    else:
        av = placeholder_avatar(display_name, sc(r_in * 2))
    av = av.resize((sc(r_in * 2), sc(r_in * 2)), Image.LANCZOS)
    amask = Image.new("L", av.size, 0)
    ImageDraw.Draw(amask).ellipse((0, 0, av.size[0] - 1, av.size[1] - 1), fill=255)
    img.paste(av, (sc(cx - r_in), sc(cy - r_in)), amask)

    draw = ImageDraw.Draw(img)
    draw.text((sc(184), sc(280)), t["title"], font=font(FONT_BOLD, 26), fill=WHITE, anchor="mm")
    draw.text((sc(184), sc(317)), "서버 태그 로그", font=font(FONT_REG, 17),
              fill=(247, 247, 250), anchor="mm")

    # ---------- 오른쪽 정보 ----------
    draw.text((sc(378), sc(60)), "정보", font=font(FONT_BOLD, 20), fill=MUTED, anchor="lm")

    # 상태 뱃지 (오른쪽 위)
    draw.rounded_rectangle(sbox((996, 38, 1060, 78)), radius=sc(16), outline=t["accent"], width=sc(2.5))
    draw.text((sc(1028), sc(58)), t["badge"], font=font(FONT_BOLD, 18), fill=WHITE, anchor="mm")

    # 닉네임
    name, nf = fit_text(draw, display_name, FONT_BOLD, 48, 600)
    draw.text((sc(378), sc(120)), name, font=nf, fill=WHITE, anchor="lm")

    # @아이디  ID 숫자
    sub_f = font(FONT_REG, 20)
    handle = f"@{username}"
    draw.text((sc(378), sc(167)), handle, font=sub_f, fill=MUTED, anchor="lm")
    x = sc(378) + draw.textlength(handle, font=sub_f) + sc(22)
    draw.text((x, sc(167)), f"ID  {user_id}", font=sub_f, fill=MUTED, anchor="lm")

    # ---------- 하단 카드 3개 ----------
    for box in [(378, 212, 679, 386), (696, 212, 874, 386), (891, 212, 1060, 386)]:
        draw.rounded_rectangle(sbox(box), radius=sc(28), fill=CARD)

    label_f = font(FONT_REG, 18)

    # 태그 카드
    draw.text((sc(404), sc(246)), "태그", font=label_f, fill=MUTED, anchor="lm")
    tag_text, tf = fit_text(draw, tag, FONT_BOLD, 46, 250)
    tag_color = WHITE if kind == "equip" else (205, 208, 235)
    draw.text((sc(404), sc(318)), tag_text, font=tf, fill=tag_color, anchor="lm")
    if kind == "release":  # 취소선
        bb = draw.textbbox((sc(404), sc(318)), tag_text, font=tf, anchor="lm")
        ly = (bb[1] + bb[3]) // 2 + sc(2)
        draw.line((bb[0] - sc(6), ly, bb[2] + sc(6), ly), fill=t["accent"], width=sc(3.5))

    # 상태 카드
    draw.text((sc(722), sc(246)), "상태", font=label_f, fill=MUTED, anchor="lm")
    pill_f = font(FONT_BOLD, 20)
    pw = draw.textlength(t["status"], font=pill_f) / S + 44
    px0, py0 = 722, 298
    draw.rounded_rectangle(sbox((px0, py0, px0 + pw, py0 + 46)), radius=sc(20),
                           outline=t["accent"], width=sc(2.5))
    draw.text((sc(px0 + pw / 2), sc(py0 + 23)), t["status"], font=pill_f, fill=WHITE, anchor="mm")

    # 날짜/시간 카드
    draw.text((sc(917), sc(246)), when.strftime("%Y.%m.%d"), font=label_f, fill=MUTED, anchor="lm")
    draw.text((sc(917), sc(321)), when.strftime("%H : %M"), font=font(FONT_BOLD, 34), fill=WHITE, anchor="lm")

    # ---------- 바깥 둥근 모서리 + 축소 ----------
    outer = rounded_mask(size, (0, 0, W, H), 48)
    img.putalpha(ImageChops.multiply(img.getchannel("A"), outer))
    img = img.resize((W, H), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


if __name__ == "__main__":
    # 샘플 이미지 생성: python card.py
    for kind in ("release", "equip"):
        data = render_card(kind, "씩씩귤", "gyul0049_77894", 1461393975817539833, "흑야")
        Path(f"sample_{kind}.png").write_bytes(data)
        print("saved", f"sample_{kind}.png")
