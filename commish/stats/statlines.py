"""Code-rendered stat lines from api.sleeper.com stat keys. Nothing here is guessed:
a component appears only when its key is present in the stats row."""

from __future__ import annotations

from collections.abc import Mapping

_SKILL_POSITIONS = {"RB", "FB", "WR", "TE"}
_IDP_POSITIONS = {"DL", "LB", "DB", "DE", "DT", "CB", "S", "OLB", "ILB", "IDP"}


def _num(stats: Mapping[str, float], key: str) -> float:
    value = stats.get(key)
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def _plural(count: float, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or singular + "s")
    return f"{_fmt(count)} {word}"


def _passing(stats: Mapping[str, float]) -> list[str]:
    attempts = _num(stats, "pass_att")
    yards = _num(stats, "pass_yd")
    if attempts <= 0 and yards == 0:
        return []
    parts = [f"{_fmt(_num(stats, 'pass_cmp'))}/{_fmt(attempts)}", f"{_fmt(yards)} yds"]
    if _num(stats, "pass_td") > 0:
        parts.append(f"{_fmt(_num(stats, 'pass_td'))} TD")
    if _num(stats, "pass_int") > 0:
        parts.append(f"{_fmt(_num(stats, 'pass_int'))} INT")
    return parts


def _rushing(stats: Mapping[str, float], label_prefix: str = "") -> list[str]:
    carries = _num(stats, "rush_att")
    yards = _num(stats, "rush_yd")
    touchdowns = _num(stats, "rush_td")
    if carries <= 0 and yards == 0 and touchdowns <= 0:
        return []
    parts: list[str] = []
    if label_prefix:
        parts.append(f"{_fmt(yards)} {label_prefix}yds")
    else:
        parts.append(f"{_fmt(carries)} car")
        parts.append(f"{_fmt(yards)} yds")
    if touchdowns > 0:
        parts.append(f"{_fmt(touchdowns)} {label_prefix}TD")
    return parts


def _receiving(stats: Mapping[str, float], with_targets: bool) -> list[str]:
    receptions = _num(stats, "rec")
    targets = _num(stats, "rec_tgt")
    yards = _num(stats, "rec_yd")
    touchdowns = _num(stats, "rec_td")
    if receptions <= 0 and targets <= 0 and yards == 0 and touchdowns <= 0:
        return []
    parts = [f"{_fmt(receptions)} rec", f"{_fmt(yards)} yds"]
    if touchdowns > 0:
        parts.append(f"{_fmt(touchdowns)} TD")
    if with_targets and targets > 0:
        parts[-1] = f"{parts[-1]} ({_fmt(targets)} tgt)"
    return parts


def _fumbles(stats: Mapping[str, float]) -> list[str]:
    lost = _num(stats, "fum_lost")
    return [f"{_fmt(lost)} fum lost"] if lost > 0 else []


def _join_sections(sections: list[list[str]]) -> str | None:
    text = "; ".join(", ".join(parts) for parts in sections if parts)
    return text or None


def _qb_line(stats: Mapping[str, float]) -> str | None:
    parts = _passing(stats)
    parts.extend(_rushing(stats, label_prefix="rush "))
    return _join_sections([parts, _fumbles(stats)])


def _rb_line(stats: Mapping[str, float]) -> str | None:
    return _join_sections([_rushing(stats), _receiving(stats, with_targets=False), _fumbles(stats)])


def _receiver_line(stats: Mapping[str, float]) -> str | None:
    return _join_sections([_receiving(stats, with_targets=True), _rushing(stats), _fumbles(stats)])


def _kicker_line(stats: Mapping[str, float]) -> str | None:
    parts: list[str] = []
    made, attempted = _num(stats, "fgm"), _num(stats, "fga")
    if made > 0 or attempted > 0:
        parts.append(f"{_fmt(made)}/{_fmt(max(made, attempted))} FG")
    made, attempted = _num(stats, "xpm"), _num(stats, "xpa")
    if made > 0 or attempted > 0:
        parts.append(f"{_fmt(made)}/{_fmt(max(made, attempted))} XP")
    return ", ".join(parts) or None


def _defense_line(stats: Mapping[str, float]) -> str | None:
    parts: list[str] = []
    if _num(stats, "sack") > 0:
        parts.append(_plural(_num(stats, "sack"), "sack"))
    if _num(stats, "int") > 0:
        parts.append(f"{_fmt(_num(stats, 'int'))} INT")
    if _num(stats, "def_td") > 0:
        parts.append(f"{_fmt(_num(stats, 'def_td'))} TD")
    if "pts_allow" in stats and stats.get("pts_allow") is not None:
        parts.append(f"{_fmt(_num(stats, 'pts_allow'))} pts allowed")
    return ", ".join(parts) or None


def _idp_line(stats: Mapping[str, float]) -> str | None:
    parts: list[str] = []
    tackles = _num(stats, "idp_tkl")
    if tackles > 0:
        parts.append(f"{_fmt(tackles)} tkl")
    if _num(stats, "idp_sack") > 0:
        parts.append(_plural(_num(stats, "idp_sack"), "sack"))
    if _num(stats, "idp_int") > 0:
        parts.append(f"{_fmt(_num(stats, 'idp_int'))} INT")
    if _num(stats, "idp_ff") > 0:
        parts.append(f"{_fmt(_num(stats, 'idp_ff'))} FF")
    return ", ".join(parts) or None


def render_stat_line(position: str | None, stats: Mapping[str, float] | None) -> str | None:
    """Render a short box-score line for the position, or None when nothing relevant is present."""
    if not stats:
        return None
    pos = (position or "").upper()
    if pos == "QB":
        return _qb_line(stats)
    if pos in {"RB", "FB"}:
        return _rb_line(stats)
    if pos in _SKILL_POSITIONS:
        return _receiver_line(stats)
    if pos == "K":
        return _kicker_line(stats)
    if pos in {"DEF", "DST", "D/ST"}:
        return _defense_line(stats)
    if pos in _IDP_POSITIONS:
        return _idp_line(stats)
    return None
