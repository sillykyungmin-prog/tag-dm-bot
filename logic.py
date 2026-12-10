"""디스코드와 무관한 순수 로직."""
import random


def draw_names(names: list[str], n: int, rng: random.Random | None = None) -> list[str]:
    """
    names에서 n개를 랜덤으로 뽑는다. names 개수 이하면 중복 없이,
    그보다 많이 필요하면 목록을 다시 섞어 이어 붙인다(이때만 중복 가능).
    """
    rng = rng or random
    out: list[str] = []
    while len(out) < n:
        pool = list(names)
        rng.shuffle(pool)
        out.extend(pool[: n - len(out)])
    return out
