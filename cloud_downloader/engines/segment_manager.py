"""Сегменты файла: динамическое деление, перераспределение работы и сохранение прогресса.

Каждый сегмент — диапазон [start, end] (включительно).
* `fetch` — следующий байт, который запросит соединение (получено из сети);
* `pos` — до этого байта данные уже записаны на диск (это и сохраняется для восстановления).

Когда свободных сегментов нет, освободившееся соединение «отбирает» вторую половину самого
большого незавершённого сегмента (work stealing) — так все соединения работают до конца файла.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Segment:
    start: int
    end: int
    pos: int
    fetch: int = -1
    active: bool = False

    def __post_init__(self) -> None:
        if self.fetch < 0:
            self.fetch = self.pos

    @property
    def remaining(self) -> int:  # ещё не запрошено
        return max(0, self.end - self.fetch + 1)

    @property
    def unwritten(self) -> int:
        return max(0, self.end - self.pos + 1)

    @property
    def done(self) -> bool:
        return self.pos > self.end


class SegmentManager:
    def __init__(self, size: int, min_split: int = 2 * 1024 * 1024, state: list[list[int]] | None = None) -> None:
        self.size = size
        self.min_split = max(64 * 1024, min_split)
        self.segments: list[Segment] = []
        if state and self._valid_state(state):
            self.segments = [Segment(s, e, p) for s, e, p in state]
        else:
            self.segments = [Segment(0, size - 1, 0)] if size > 0 else []

    def _valid_state(self, state: list[list[int]]) -> bool:
        """Сегменты должны покрывать файл целиком без дыр и наложений."""
        try:
            items = sorted((int(s), int(e), int(p)) for s, e, p in state)
        except (TypeError, ValueError):
            return False
        expect = 0
        for s, e, p in items:
            if s != expect or e < s or not (s <= p <= e + 1):
                return False
            expect = e + 1
        return expect == self.size

    # -------------------------------------------------------------- распределение работы
    def acquire(self) -> Segment | None:
        for seg in self.segments:
            if not seg.active and seg.remaining > 0:
                seg.active = True
                seg.fetch = seg.pos  # недописанное (из буфера прерванного соединения) перекачиваем
                return seg
        return self._steal()

    def _steal(self) -> Segment | None:
        victim = max((s for s in self.segments if s.active), key=lambda s: s.remaining, default=None)
        if victim is None or victim.remaining < 2 * self.min_split:
            return None
        mid = victim.fetch + victim.remaining // 2
        new = Segment(mid, victim.end, mid, active=True)
        victim.end = mid - 1
        self.segments.append(new)
        self.segments.sort(key=lambda s: s.start)
        return new

    def release(self, seg: Segment) -> None:
        seg.active = False
        seg.fetch = seg.pos

    def presplit(self, parts: int) -> None:
        """Начальное деление (используется, если размер известен заранее)."""
        if len(self.segments) != 1 or self.segments[0].pos != 0 or parts <= 1:
            return
        chunk = max(self.min_split, self.size // parts)
        segs: list[Segment] = []
        start = 0
        while start < self.size:
            end = min(self.size - 1, start + chunk - 1)
            if self.size - end - 1 < self.min_split:
                end = self.size - 1
            segs.append(Segment(start, end, start))
            start = end + 1
        self.segments = segs

    # -------------------------------------------------------------- состояние
    @property
    def complete(self) -> bool:
        return all(s.done for s in self.segments)

    @property
    def written(self) -> int:
        return sum(s.pos - s.start for s in self.segments)

    @property
    def active_count(self) -> int:
        return sum(1 for s in self.segments if s.active)

    def missing_ranges(self) -> list[tuple[int, int]]:
        return [(s.pos, s.end) for s in self.segments if not s.done]

    def to_state(self) -> list[list[int]]:
        # Соседние завершённые сегменты склеиваем, чтобы состояние оставалось компактным.
        out: list[list[int]] = []
        for s in sorted(self.segments, key=lambda x: x.start):
            if out and out[-1][2] == out[-1][1] + 1 and s.done:
                out[-1][1] = s.end
                out[-1][2] = s.end + 1
                continue
            out.append([s.start, s.end, s.pos])
        return out
