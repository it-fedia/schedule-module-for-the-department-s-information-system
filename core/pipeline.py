from __future__ import annotations

from pathlib import Path

import pandas as pd

from .export import build_teacher_timetable, save_department_timetable
from .matching import merge_schedule_with_teachers
from .mappings import apply_mappings, load_mappings
from .sched_parser import read_schedule
from .un_parser import read_un
from .normalize import _txt, best_disc_match


def _is_department_slot(disc_key: str, kind: str, un_expanded: pd.DataFrame, fuzzy_threshold: float = 0.72) -> bool:
    disc_key = _txt(disc_key)
    kind = _txt(kind)

    if not disc_key or un_expanded is None or len(un_expanded) == 0:
        return False

    if "disc_key" not in un_expanded.columns:
        return False

    un_work = un_expanded.copy()
    un_work["disc_key"] = un_work["disc_key"].astype(str).map(_txt)

    exact = un_work[un_work["disc_key"] == disc_key]
    if len(exact) > 0:
        return True

    if "Вид_работы_норм" in un_work.columns and kind:
        same_kind = un_work[un_work["Вид_работы_норм"].astype(str).map(_txt) == kind]
    else:
        same_kind = un_work

    cand_discs = same_kind["disc_key"].dropna().astype(str).map(_txt).unique().tolist()
    cand_discs = [x for x in cand_discs if x]

    if not cand_discs:
        return False

    best, score = best_disc_match(disc_key, cand_discs)
    return bool(best and score >= fuzzy_threshold)


def _build_hint_keys(sched_norm: pd.DataFrame) -> set[tuple[str, str, str]]:
    if sched_norm is None or len(sched_norm) == 0:
        return set()

    work = sched_norm.copy()

    if "teacher_hint" not in work.columns:
        return set()

    work["teacher_hint"] = work["teacher_hint"].astype(str).map(_txt)
    work["Учебная группа"] = work["Учебная группа"].astype(str).map(_txt)
    work["disc_key"] = work["disc_key"].astype(str).map(_txt)
    work["Вид_занятия_норм"] = work["Вид_занятия_норм"].astype(str).map(_txt)

    work = work[work["teacher_hint"] != ""].copy()

    return set(
        zip(
            work["Учебная группа"],
            work["disc_key"],
            work["Вид_занятия_норм"],
        )
    )


def build_timetable_bundle(run_path: Path, sched_path: Path, out_dir: Path, mappings_path: Path) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    run_path = Path(run_path)
    sched_path = Path(sched_path)
    mappings_path = Path(mappings_path)

    un_raw, un_expanded = read_un(run_path)
    sched_parsed, sched_norm = read_schedule(sched_path)

    merged, lowconf = merge_schedule_with_teachers(sched_norm, un_expanded)

    mappings = load_mappings(mappings_path)
    merged = apply_mappings(merged, mappings)

    schedule_with_teachers = out_dir / "schedule_with_teachers.xlsx"
    timetable_by_teachers = out_dir / "timetable_by_teachers.xlsx"
    unmatched_slots = out_dir / "unmatched_slots.xlsx"
    un_expanded_path = out_dir / "un_svodnaya_expanded.xlsx"

    lowconf_path = out_dir / "lowconf_matches.xlsx"
    conflicts_path = out_dir / "teacher_conflicts.xlsx"
    un_raw_path = out_dir / "un_svodnaya.xlsx"
    sched_parsed_path = out_dir / "расписание_по_группам_разобранное.xlsx"
    sched_norm_path = out_dir / "расписание_по_группам_norm.xlsx"

    un_raw.to_excel(un_raw_path, index=False)
    un_expanded.to_excel(un_expanded_path, index=False)
    sched_parsed.to_excel(sched_parsed_path, index=False)
    sched_norm.to_excel(sched_norm_path, index=False)

    merged.to_excel(schedule_with_teachers, index=False)

    hint_keys = _build_hint_keys(sched_norm)

    unmatched = merged.copy()
    if "Преподаватель" not in unmatched.columns:
        unmatched["Преподаватель"] = pd.NA

    if "teacher_hint" not in unmatched.columns:
        unmatched["teacher_hint"] = ""

    unmatched = unmatched[unmatched["Преподаватель"].isna()].copy()

    unmatched["teacher_hint"] = unmatched["teacher_hint"].astype(str).map(_txt)
    unmatched["Учебная группа"] = unmatched["Учебная группа"].astype(str).map(_txt)
    unmatched["disc_key"] = unmatched["disc_key"].astype(str).map(_txt)
    unmatched["Вид_занятия_норм"] = unmatched["Вид_занятия_норм"].astype(str).map(_txt)

    unmatched = unmatched[unmatched["teacher_hint"] == ""].copy()

    if hint_keys:
        unmatched["_has_hint_pair"] = unmatched.apply(
            lambda r: (
                r.get("Учебная группа", ""),
                r.get("disc_key", ""),
                r.get("Вид_занятия_норм", ""),
            ) in hint_keys,
            axis=1,
        )
        unmatched = unmatched[~unmatched["_has_hint_pair"]].copy()

    if len(unmatched) > 0:
        unmatched["_is_department"] = unmatched.apply(
            lambda r: _is_department_slot(
                disc_key=r.get("disc_key", ""),
                kind=r.get("Вид_занятия_норм", ""),
                un_expanded=un_expanded,
                fuzzy_threshold=0.72,
            ),
            axis=1,
        )
        unmatched = unmatched[unmatched["_is_department"]].copy()

    cols = [
        "День недели",
        "Пара",
        "Время",
        "Учебная группа",
        "Дисциплина",
        "Вид_занятия",
        "Аудитория",
        "disc_key",
        "Вид_занятия_норм",
        "teacher_hint",
    ]
    cols = [c for c in cols if c in unmatched.columns]
    unmatched[cols].to_excel(unmatched_slots, index=False)

    if isinstance(lowconf, pd.DataFrame) and len(lowconf) > 0:
        lowconf.to_excel(lowconf_path, index=False)
    else:
        if lowconf_path.exists():
            lowconf_path.unlink(missing_ok=True)

    pivot, conflicts = build_teacher_timetable(merged)
    raw_timetable_by_teachers = out_dir / "timetable_by_teachers_raw.xlsx"
    pivot.to_excel(raw_timetable_by_teachers, index=False)
    save_department_timetable(merged, timetable_by_teachers)

    if isinstance(conflicts, pd.DataFrame) and len(conflicts) > 0:
        conflicts.to_excel(conflicts_path, index=False)
    else:
        if conflicts_path.exists():
            conflicts_path.unlink(missing_ok=True)

    total = int(len(merged))
    matched = int(merged["Преподаватель"].notna().sum()) if "Преподаватель" in merged.columns else 0
    unmatched_n = int(total - matched)
    lowconf_n = int(len(lowconf)) if isinstance(lowconf, pd.DataFrame) else 0
    conflicts_n = int(len(conflicts)) if isinstance(conflicts, pd.DataFrame) else 0

    return {
        "stats": {
            "total_slots": total,
            "matched": matched,
            "unmatched": unmatched_n,
            "lowconf": lowconf_n,
            "conflicts": conflicts_n,
        },
        "files": {
            "out": str(timetable_by_teachers),
            "unmatched": str(unmatched_slots),
            "un_expanded": str(un_expanded_path),
            "schedule_with_teachers": str(schedule_with_teachers),
        },
    }