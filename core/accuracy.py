import re
from pathlib import Path

import pandas as pd

from .sched_parser import read_schedule


def _txt(x) -> str:
    if pd.isna(x):
        return ""
    return str(x).strip()


def normalize_disc(s: str) -> str:
    s = _txt(s).lower().replace("ё", "е")

    # для расписания 2-го типа в названии предмета часто присутствует маркер недели: [В] / [Н]
    s = re.sub(r"^\s*\[[^\]]+\]\s*", " ", s)

    replacements = {
        r"\bит\b": "информационных технологий",
        r"\bикт\b": "информационно коммуникационных технологий",
        r"\bбд\b": "баз данных",
        r"\bсубд\b": "системы управления базами данных",
        r"\bэем\b": "электронных вычислительных машин",
        r"\bэвм\b": "электронных вычислительных машин",
    }
    for pattern, repl in replacements.items():
        s = re.sub(pattern, repl, s)

    s = re.sub(r"\([^)]*\)", " ", s)
    s = s.replace("\\", " ").replace("/", " ")
    s = re.sub(r"\b[абвгде]\)\s*", " ", s)
    s = re.sub(r"[\[\].,:;!?«»\"'`]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def disc_tokens(s: str) -> set[str]:
    s = normalize_disc(s)
    if not s:
        return set()

    toks = [t for t in re.split(r"\s+", s) if t]

    stop = {
        "и", "в", "во", "на", "по", "для", "о", "об", "к", "из", "с", "со", "при", "или", "а",
        "введение", "основы", "методы", "метод", "технологии", "технология",
        "системы", "система", "современные", "современный",
        "практикум", "курс", "дисциплина", "модуль", "часть",
    }

    return {t for t in toks if t not in stop and len(t) > 2}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    uni = len(a | b)
    return inter / uni if uni else 0.0


def subjects_equivalent(a: str, b: str, threshold: float = 0.72) -> bool:
    na = normalize_disc(a)
    nb = normalize_disc(b)

    if not na or not nb:
        return False

    if na == nb:
        return True

    ta = disc_tokens(na)
    tb = disc_tokens(nb)
    return jaccard(ta, tb) >= threshold


def normalize_kind(kind: str):
    s = _txt(kind).lower()
    s = s.replace(".", " ")
    s = re.sub(r"\s+", " ", s).strip()

    if "лек" in s:
        return "лек"
    if "сем" in s or s == "пр" or "практ" in s:
        return "сем"
    if "лаб" in s or "лр" in s:
        return "лаб"
    return None


def normalize_day(day: str) -> str:
    s = _txt(day).upper()
    s = s.replace("ПОНЕДЕЛЬНИК", "ПН")
    s = s.replace("ВТОРНИК", "ВТ")
    s = s.replace("СРЕДА", "СР")
    s = s.replace("ЧЕТВЕРГ", "ЧТ")
    s = s.replace("ПЯТНИЦА", "ПТ")
    s = s.replace("СУББОТА", "СБ")
    s = s.replace("ВОСКРЕСЕНЬЕ", "ВС")
    return s


def normalize_teacher(value: str) -> str:
    s = _txt(value).replace("ё", "е")
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""

    if s.lower() == "вакансия":
        return "вакансия"

    m = re.match(r"^([А-ЯЁA-Z][а-яёa-z-]+)\s+([А-ЯЁA-Z])[а-яёa-z-]*\s+([А-ЯЁA-Z])[а-яёa-z-]*$", s)
    if m:
        return f"{m.group(1)} {m.group(2)}.{m.group(3)}."

    m = re.match(r"^([А-ЯЁA-Z][а-яёa-z-]+)\s+([А-ЯЁA-Z])\.?\s*([А-ЯЁA-Z])\.?$", s)
    if m:
        return f"{m.group(1)} {m.group(2)}.{m.group(3)}."

    return s


def _safe_div(a: float, b: float) -> float:
    return float(a / b) if b else 0.0


def expand_group_numbers(num_str: str) -> list[str]:
    s = _txt(num_str).replace(" ", "")
    if not s:
        return []

    tokens = [t for t in s.split(",") if t]
    if not tokens:
        return []

    suffix = None
    for t in tokens:
        if "-" in t:
            suffix = t.split("-", 1)[1]
            break

    out = []
    for t in tokens:
        if "-" in t:
            out.append(t)
        else:
            out.append(f"{t}-{suffix}" if suffix else t)

    return list(dict.fromkeys(out))


def build_reference_pairs(un_file: Path) -> pd.DataFrame:
    df = pd.read_excel(un_file)

    required_cols = {"Преподаватель", "Дисциплина", "Вид_работы", "Код_группы", "Номер_группы"}
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(f"В эталонном файле отсутствуют колонки: {sorted(missing)}")

    rows = []
    for _, r in df.iterrows():
        teacher = normalize_teacher(r.get("Преподаватель"))
        disc_key = normalize_disc(r.get("Дисциплина"))
        kind = normalize_kind(r.get("Вид_работы"))
        code = _txt(r.get("Код_группы"))
        nums = expand_group_numbers(r.get("Номер_группы"))

        if not teacher or not disc_key or not kind or not code or not nums:
            continue

        for gn in nums:
            rows.append({
                "teacher": teacher,
                "group": f"{code}-{gn}",
                "disc_key": disc_key,
                "kind": kind,
            })

    ref = pd.DataFrame(rows)
    if len(ref) == 0:
        return pd.DataFrame(columns=["teacher", "group", "disc_key", "kind"])

    return ref.drop_duplicates().reset_index(drop=True)


def build_reference_pairs_from_schedule(schedule_file: Path) -> pd.DataFrame:
    sched_df, _ = read_schedule(schedule_file)
    rows = []
    for _, r in sched_df.iterrows():
        teacher = normalize_teacher(r.get("teacher_hint") or r.get("Преподаватель") or r.get("teacher"))
        disc_key = normalize_disc(r.get("Дисциплина_sched") or r.get("Дисциплина"))
        kind = normalize_kind(r.get("Вид_занятия") or r.get("Вид_работы"))
        group = _txt(r.get("Учебная группа") or r.get("group"))
        if not teacher or not disc_key or not kind or not group:
            continue
        rows.append({
            "teacher": teacher,
            "group": group,
            "disc_key": disc_key,
            "kind": kind,
        })

    ref = pd.DataFrame(rows)
    if len(ref) == 0:
        return pd.DataFrame(columns=["teacher", "group", "disc_key", "kind"])
    return ref.drop_duplicates().reset_index(drop=True)


def _extract_group_from_tail(part: str) -> str:
    s = _txt(part)
    if not s:
        return ""

    m = re.search(r"([A-Za-zА-Яа-яЁё0-9]+-[A-Za-zА-Яа-яЁё0-9]+-\d{2}-\d{2})$", s)
    if m:
        return m.group(1)

    m = re.search(r"([A-Za-zА-Яа-яЁё0-9]+-\d{2}-\d{2})$", s)
    if m:
        return m.group(1)

    return ""


def _parse_generated_line(line: str) -> dict:
    line = _txt(line)
    parts = [p.strip() for p in line.split(";") if p.strip()]

    disc = parts[0] if len(parts) >= 1 else ""
    kind = parts[1] if len(parts) >= 2 else ""
    room = ""
    group = ""

    if len(parts) >= 3:
        tail = parts[-1]
        maybe_group = _extract_group_from_tail(tail)
        if maybe_group:
            group = maybe_group
            if len(parts) >= 4:
                room = parts[-2]
        else:
            room = tail

    return {
        "disc_key": normalize_disc(disc),
        "kind": normalize_kind(kind),
        "room": _txt(room),
        "group": _txt(group),
        "raw": line,
    }


def _empty_pred_df() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "teacher", "group", "disc_key", "kind",
        "raw", "day", "pair", "time"
    ])


def _parse_pairs_from_teacher_pivot(df: pd.DataFrame) -> pd.DataFrame:
    fixed_cols = {"День недели", "Пара", "Время"}
    teacher_cols = [c for c in df.columns if c not in fixed_cols]

    rows = []
    for _, r in df.iterrows():
        day = normalize_day(r.get("День недели"))
        pair = r.get("Пара")
        time = _txt(r.get("Время"))

        for teacher in teacher_cols:
            cell = r.get(teacher)
            if pd.isna(cell) or not str(cell).strip():
                continue

            for line in str(cell).split("\n"):
                line = _txt(line)
                if not line:
                    continue

                parsed = _parse_generated_line(line)
                rows.append({
                    "teacher": normalize_teacher(teacher),
                    "group": parsed["group"],
                    "disc_key": parsed["disc_key"],
                    "kind": parsed["kind"],
                    "raw": parsed["raw"],
                    "day": day,
                    "pair": pair,
                    "time": time,
                })

    pred = pd.DataFrame(rows)
    if len(pred) == 0:
        return _empty_pred_df()

    pred = pred[(pred["teacher"] != "") & (pred["disc_key"] != "")].copy()
    return pred.reset_index(drop=True)


def _parse_pairs_from_row_table(df: pd.DataFrame) -> pd.DataFrame:
    rows = []

    teacher_col = None
    for candidate in ["Преподаватель", "teacher_hint", "teacher"]:
        if candidate in df.columns:
            teacher_col = candidate
            break

    disc_col = "Дисциплина_sched" if "Дисциплина_sched" in df.columns else "Дисциплина" if "Дисциплина" in df.columns else None
    kind_col = "Вид_занятия" if "Вид_занятия" in df.columns else "Вид_работы" if "Вид_работы" in df.columns else None
    group_col = "Учебная группа" if "Учебная группа" in df.columns else "group" if "group" in df.columns else None

    if not teacher_col or not disc_col or not kind_col or not group_col:
        return _empty_pred_df()

    for _, r in df.iterrows():
        teacher = normalize_teacher(r.get(teacher_col))
        disc = _txt(r.get(disc_col))
        kind = normalize_kind(r.get(kind_col))
        group = _txt(r.get(group_col))

        if not teacher or not disc or not kind or not group:
            continue

        rows.append({
            "teacher": teacher,
            "group": group,
            "disc_key": normalize_disc(disc),
            "kind": kind,
            "raw": disc,
            "day": normalize_day(r.get("День недели")),
            "pair": r.get("Пара"),
            "time": _txt(r.get("Время")),
        })

    pred = pd.DataFrame(rows)
    if len(pred) == 0:
        return _empty_pred_df()
    return pred.reset_index(drop=True)


def _parse_pairs_from_raw_schedule(gen_file: Path) -> pd.DataFrame:
    sched_df, _ = read_schedule(gen_file)
    return _parse_pairs_from_row_table(sched_df)


def parse_generated_pairs(gen_file: Path) -> pd.DataFrame:
    df = pd.read_excel(gen_file)

    fixed_cols = {"День недели", "Пара", "Время"}
    cols = set(df.columns)

    if fixed_cols.issubset(cols) and "Учебная группа" in cols:
        return _parse_pairs_from_row_table(df)

    if fixed_cols.issubset(cols):
        return _parse_pairs_from_teacher_pivot(df)

    return _parse_pairs_from_raw_schedule(gen_file)


def _disc_match_mask(df: pd.DataFrame, disc_key: str, threshold: float = 0.72) -> pd.Series:
    if len(df) == 0:
        return pd.Series(dtype=bool)

    return df["disc_key"].apply(lambda x: subjects_equivalent(disc_key, x, threshold=threshold))


def classify_assignment_error(pred_row: pd.Series, ref_df: pd.DataFrame) -> str:
    teacher = _txt(pred_row.get("teacher"))
    group = _txt(pred_row.get("group"))
    disc_key = _txt(pred_row.get("disc_key"))
    kind = _txt(pred_row.get("kind"))

    if not group:
        return "no_group_in_output"

    same_teacher_group_kind = ref_df[
        (ref_df["teacher"] == teacher) &
        (ref_df["group"] == group) &
        (ref_df["kind"] == kind)
    ]
    if len(same_teacher_group_kind) > 0:
        if _disc_match_mask(same_teacher_group_kind, disc_key).any():
            return "ok"

    same_group_disc_kind = ref_df[
        (ref_df["group"] == group) &
        (ref_df["kind"] == kind)
    ]
    if len(same_group_disc_kind) > 0:
        same_group_disc_kind = same_group_disc_kind[_disc_match_mask(same_group_disc_kind, disc_key)]
        if len(same_group_disc_kind) > 0:
            return "wrong_teacher"

    same_teacher_disc_kind = ref_df[
        (ref_df["teacher"] == teacher) &
        (ref_df["kind"] == kind)
    ]
    if len(same_teacher_disc_kind) > 0:
        same_teacher_disc_kind = same_teacher_disc_kind[_disc_match_mask(same_teacher_disc_kind, disc_key)]
        if len(same_teacher_disc_kind) > 0:
            return "wrong_group"

    same_teacher_disc = ref_df[ref_df["teacher"] == teacher]
    if len(same_teacher_disc) > 0:
        same_teacher_disc = same_teacher_disc[_disc_match_mask(same_teacher_disc, disc_key)]
        if len(same_teacher_disc) > 0:
            return "wrong_kind_or_group"

    same_group_disc = ref_df[ref_df["group"] == group]
    if len(same_group_disc) > 0:
        same_group_disc = same_group_disc[_disc_match_mask(same_group_disc, disc_key)]
        if len(same_group_disc) > 0:
            return "wrong_teacher_or_kind"

    same_disc = ref_df[_disc_match_mask(ref_df, disc_key)]
    if len(same_disc) > 0:
        return "subject_exists_but_assignment_wrong"

    return "no_reference"


def _detect_reference_mode(un_file: Path, gen_file: Path) -> tuple[str, Path]:
    sched_file = gen_file.parent / "sched.xlsx"
    if sched_file.exists():
        try:
            sched_df, _ = read_schedule(sched_file)
            # 2-й тип шаблона: преподаватель приходит именно из исходного расписания,
            # что в парсере помечается teacher_source == "schedule" / format == "tdsheet".
            if "teacher_source" in sched_df.columns:
                src = sched_df["teacher_source"].fillna("").astype(str).str.strip().str.lower()
                if src.eq("schedule").any():
                    return "schedule", sched_file
            if "schedule_format" in sched_df.columns:
                fmt = sched_df["schedule_format"].fillna("").astype(str).str.strip().str.lower()
                if fmt.eq("tdsheet").any():
                    return "schedule", sched_file
        except Exception:
            pass
    return "un", un_file


def compute_assignment_quality(un_file: Path, gen_file: Path) -> dict:
    ref_mode, ref_source = _detect_reference_mode(un_file, gen_file)
    ref_df = build_reference_pairs_from_schedule(ref_source) if ref_mode == "schedule" else build_reference_pairs(un_file)
    pred_df = parse_generated_pairs(gen_file)

    empty_summary = pd.DataFrame(columns=[
        "Преподаватель", "total", "correct", "wrong", "precision"
    ])
    empty_details = pd.DataFrame(columns=[
        "teacher", "group", "disc_key", "kind",
        "raw", "day", "pair", "time", "is_correct", "error_type"
    ])

    if len(pred_df) == 0:
        return {
            "summary": empty_summary,
            "details": empty_details,
            "wrong_details": empty_details,
            "precision": 0.0,
            "recall": 1.0,
            "f1": 0.0,
            "correct_count": 0,
            "wrong_count": 0,
            "total_count": 0,
            "missing_reference_count": 0,
            "errors_by_type": {},
            "reference_mode": ref_mode,
            "reference_source": str(ref_source),
        }

    def row_is_correct(pred_row: pd.Series, ref_data: pd.DataFrame) -> bool:
        teacher = _txt(pred_row.get("teacher"))
        group = _txt(pred_row.get("group"))
        disc_key = _txt(pred_row.get("disc_key"))
        kind = _txt(pred_row.get("kind"))

        if not teacher or not group or not disc_key or not kind:
            return False

        subset = ref_data[
            (ref_data["teacher"] == teacher) &
            (ref_data["group"] == group) &
            (ref_data["kind"] == kind)
        ]

        if len(subset) == 0:
            return False

        for _, rr in subset.iterrows():
            if subjects_equivalent(disc_key, rr["disc_key"], threshold=0.72):
                return True

        return False

    pred_df = pred_df.copy()
    pred_df["is_correct"] = pred_df.apply(
        lambda r: row_is_correct(r, ref_df),
        axis=1,
    )

    pred_df["error_type"] = pred_df.apply(
        lambda r: "ok" if r["is_correct"] else classify_assignment_error(r, ref_df),
        axis=1,
    )

    pred_unique = pred_df[["teacher", "group", "disc_key", "kind"]].drop_duplicates().reset_index(drop=True)
    ref_unique = ref_df[["teacher", "group", "disc_key", "kind"]].drop_duplicates().reset_index(drop=True)

    matched_pred = set()
    for pi, pr in pred_unique.iterrows():
        for _, rr in ref_unique.iterrows():
            if (
                _txt(pr["teacher"]) == _txt(rr["teacher"]) and
                _txt(pr["group"]) == _txt(rr["group"]) and
                _txt(pr["kind"]) == _txt(rr["kind"]) and
                subjects_equivalent(pr["disc_key"], rr["disc_key"], threshold=0.72)
            ):
                matched_pred.add(pi)
                break

    tp = len(matched_pred)
    fp = len(pred_unique) - tp

    precision = _safe_div(tp, tp + fp)
    recall = 1.0
    f1 = precision
    fn = 0

    summary_df = (
        pred_df.groupby("teacher", as_index=False)
        .agg(
            total=("raw", "count"),
            correct=("is_correct", "sum"),
        )
        .rename(columns={"teacher": "Преподаватель"})
    )
    summary_df["wrong"] = summary_df["total"] - summary_df["correct"]
    summary_df["precision"] = summary_df.apply(
        lambda r: _safe_div(r["correct"], r["total"]),
        axis=1,
    )
    summary_df = summary_df.sort_values(
        ["precision", "wrong", "total"],
        ascending=[False, True, False]
    ).reset_index(drop=True)

    wrong_details = pred_df.loc[
        ~pred_df["is_correct"],
        ["teacher", "group", "disc_key", "kind", "raw", "day", "pair", "time", "error_type"]
    ].copy()

    errors_by_type = (
        wrong_details["error_type"].value_counts().to_dict()
        if len(wrong_details) > 0 else {}
    )

    return {
        "summary": summary_df,
        "details": pred_df,
        "wrong_details": wrong_details,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "correct_count": int(pred_df["is_correct"].sum()),
        "wrong_count": int((~pred_df["is_correct"]).sum()),
        "total_count": int(len(pred_df)),
        "missing_reference_count": int(fn),
        "errors_by_type": errors_by_type,
        "reference_mode": ref_mode,
        "reference_source": str(ref_source),
    }


def compute_compactness(gen_file: Path) -> tuple[pd.DataFrame, float]:
    pred_df = parse_generated_pairs(gen_file)
    if len(pred_df) == 0:
        empty = pd.DataFrame(columns=[
            "teacher", "active_days", "slots", "one_slot_days",
            "gaps", "window_density", "target_days_score",
            "single_slot_score", "compactness_score"
        ])
        return empty, 0.0

    work = pred_df.copy()
    work["pair"] = pd.to_numeric(work["pair"], errors="coerce")
    work = work.dropna(subset=["teacher", "day", "pair"]).copy()

    rows = []
    for teacher, tg in work.groupby("teacher"):
        active_days = int(tg["day"].nunique())
        slots = int(len(tg))

        one_slot_days = 0
        gaps = 0

        for _, dg in tg.groupby("day"):
            pairs = sorted(set(int(x) for x in dg["pair"].dropna().tolist()))
            if len(pairs) == 1:
                one_slot_days += 1
            if len(pairs) >= 2:
                gaps += sum(max(0, b - a - 1) for a, b in zip(pairs, pairs[1:]))

        window_density = _safe_div(slots, slots + gaps)

        if 2 <= active_days <= 3:
            target_days_score = 1.0
        elif active_days in (1, 4):
            target_days_score = 0.5
        else:
            target_days_score = 0.0

        single_slot_score = 1.0 - _safe_div(one_slot_days, active_days)

        compactness_score = (
            window_density +
            target_days_score +
            single_slot_score
        ) / 3

        rows.append({
            "teacher": teacher,
            "active_days": active_days,
            "slots": slots,
            "one_slot_days": one_slot_days,
            "gaps": gaps,
            "window_density": round(window_density, 4),
            "target_days_score": round(target_days_score, 4),
            "single_slot_score": round(single_slot_score, 4),
            "compactness_score": round(compactness_score, 4),
        })

    out = pd.DataFrame(rows).sort_values(
        ["compactness_score", "slots"],
        ascending=[False, False]
    ).reset_index(drop=True)

    overall = float(out["compactness_score"].mean()) if len(out) > 0 else 0.0
    return out, overall


def compute_conflicts(gen_file: Path) -> tuple[pd.DataFrame, float]:
    pred_df = parse_generated_pairs(gen_file)
    if len(pred_df) == 0:
        empty = pd.DataFrame(columns=[
            "teacher", "day", "pair", "time", "count_rows"
        ])
        return empty, 1.0

    work = pred_df.copy()
    work["pair"] = pd.to_numeric(work["pair"], errors="coerce")
    work = work.dropna(subset=["teacher", "day", "pair"]).copy()

    work["disc_norm"] = work["disc_key"].apply(normalize_disc)
    work["kind_norm"] = work["kind"].apply(_txt)

    grouped = (
        work.groupby(["teacher", "day", "pair", "time"], as_index=False)
        .agg(
            count_rows=("disc_norm", "size"),
            unique_discs=("disc_norm", "nunique"),
            unique_kinds=("kind_norm", "nunique"),
        )
    )

    conflicts = grouped[
        (grouped["unique_discs"] > 1) |
        (grouped["unique_kinds"] > 1)
    ].copy()

    total_teacher_slots = len(grouped)
    conflict_score = 1.0 - _safe_div(len(conflicts), total_teacher_slots)

    return conflicts.reset_index(drop=True), float(conflict_score)


def compute_overall_quality(
    strict_f1: float,
    compactness_overall: float,
    conflict_score: float,
) -> float:
    quality = (
        0.75 * strict_f1 +
        0.25 * compactness_overall
    )
    return float(round(quality, 6))


def compute_accuracy_bundle(un_file: Path, gen_file: Path) -> dict:
    strict = compute_assignment_quality(un_file, gen_file)
    compact_summary, compact_overall = compute_compactness(gen_file)
    conflicts_df, conflict_score = compute_conflicts(gen_file)

    overall_quality = compute_overall_quality(
        strict_f1=float(strict.get("f1", 0) or 0),
        compactness_overall=float(compact_overall or 0),
        conflict_score=float(conflict_score or 0),
    )

    return {
        "strict_assignment": {
            "summary": strict["summary"],
            "details": strict["details"],
            "wrong_details": strict["wrong_details"],
            "precision": strict["precision"],
            "recall": strict["recall"],
            "f1": strict["f1"],
            "correct_count": strict["correct_count"],
            "wrong_count": strict["wrong_count"],
            "total_count": strict["total_count"],
            "missing_reference_count": strict["missing_reference_count"],
            "errors_by_type": strict["errors_by_type"],
            "reference_mode": strict.get("reference_mode"),
            "reference_source": strict.get("reference_source"),
        },
        "compactness": {
            "summary": compact_summary,
            "overall_score": compact_overall,
        },
        "conflicts": {
            "details": conflicts_df,
            "count": int(len(conflicts_df)),
            "score": conflict_score,
        },
        "overall_quality": overall_quality,
    }
