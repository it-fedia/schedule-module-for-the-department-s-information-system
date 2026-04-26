import os
import json
import hashlib
import secrets
import shutil
import logging
from datetime import datetime
from pathlib import Path

import pandas as pd
from flask import Flask, jsonify, request, render_template, send_file

from core.pipeline import build_timetable_bundle
from core.mappings import add_rule
from core.accuracy import compute_accuracy_bundle

# Настройка логирования
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = secrets.token_hex(16)

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
DATA.mkdir(parents=True, exist_ok=True)

SESSIONS_DIR = BASE / "sessions"
SESSIONS_DIR.mkdir(exist_ok=True)

ACCURACY_HISTORY_PATH = DATA / "accuracy_history.json"

# Хранилище текущей сессии (в памяти, для простоты)
_current_session = None


def create_session():
    """Создает новую сессию"""
    session_id = secrets.token_hex(8)
    session_dir = SESSIONS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    logger.info(f"Создана сессия: {session_id}")
    return session_id, session_dir


def get_current_session():
    """Возвращает текущую сессию"""
    global _current_session
    if _current_session is None:
        logger.info("Нет активной сессии")
        return None, None

    session_dir = SESSIONS_DIR / _current_session
    if session_dir.exists():
        return _current_session, session_dir

    logger.warning(f"Сессия {_current_session} не найдена")
    return None, None


def set_current_session(session_id):
    """Устанавливает текущую сессию"""
    global _current_session
    _current_session = session_id
    logger.info(f"Установлена сессия: {session_id}")


def get_session_mappings_path(session_dir: Path) -> Path:
    """Путь к mappings текущей сессии"""
    return session_dir / "mappings.json"


def load_accuracy_history() -> list[dict]:
    """Загрузка истории метрик из JSON"""
    if not ACCURACY_HISTORY_PATH.exists():
        return []

    try:
        with ACCURACY_HISTORY_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, list):
            return []

        normalized = []
        for row in data:
            if not isinstance(row, dict):
                continue

            normalized.append({
                "created_at": row.get("created_at", row.get("timestamp", "")),
                "session_id": row.get("session_id", ""),
                "strict_precision": float(row.get("strict_precision", row.get("precision", 0)) or 0),
                "strict_recall": float(row.get("strict_recall", row.get("recall", 0)) or 0),
                "strict_f1": float(row.get("strict_f1", row.get("f1", 0)) or 0),
                "compactness_overall": float(row.get("compactness_overall", row.get("compactness", 0)) or 0),
                "overall_score": float(row.get("overall_score", row.get("quality", 0)) or 0),
                "total_pairs": int(row.get("total_pairs", row.get("total_count", 0)) or 0),
                "correct_pairs": int(row.get("correct_pairs", row.get("correct_count", 0)) or 0),
                "wrong_pairs": int(row.get("wrong_pairs", row.get("wrong_count", 0)) or 0),
                "missing_reference_count": int(row.get("missing_reference_count", 0) or 0),
                "signature": row.get("signature", ""),
            })

        return normalized
    except Exception as e:
        logger.error(f"Ошибка чтения accuracy_history.json: {e}", exc_info=True)
        return []


def save_accuracy_history(history: list[dict]) -> None:
    """Сохраняет историю метрик"""
    ACCURACY_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACCURACY_HISTORY_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    tmp.replace(ACCURACY_HISTORY_PATH)


def build_accuracy_snapshot(session_id: str, bundle: dict) -> dict:
    """Строит снапшот метрик для сохранения"""
    strict_block = bundle.get("strict_assignment", {})
    compact_block = bundle.get("compactness", {})

    snapshot = {
        "session_id": session_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "strict_precision": float(strict_block.get("precision", 0) or 0),
        "strict_recall": float(strict_block.get("recall", 0) or 0),
        "strict_f1": float(strict_block.get("f1", 0) or 0),
        "compactness_overall": float(compact_block.get("overall_score", 0) or 0),
        "overall_score": float(bundle.get("overall_quality", 0) or 0),
        "total_pairs": int(strict_block.get("total_count", 0) or 0),
        "correct_pairs": int(strict_block.get("correct_count", 0) or 0),
        "wrong_pairs": int(strict_block.get("wrong_count", 0) or 0),
        "missing_reference_count": int(strict_block.get("missing_reference_count", 0) or 0),
    }

    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    snapshot["signature"] = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return snapshot


def persist_accuracy_snapshot(session_id: str, bundle: dict) -> dict:
    """
    Сохраняет снапшот в историю.
    Если последний снапшот по этой сессии совпадает по signature, повторно не сохраняет.
    """
    snapshot = build_accuracy_snapshot(session_id, bundle)
    history = load_accuracy_history()

    same_session = [x for x in history if x.get("session_id") == session_id]
    if same_session:
        last = same_session[-1]
        if last.get("signature") == snapshot["signature"]:
            return snapshot

    history.append(snapshot)
    save_accuracy_history(history)
    logger.info(f"Сохранен снапшот accuracy для сессии {session_id}")
    return snapshot


def get_accuracy_progress() -> list[dict]:
    """Возвращает историю метрик, отсортированную по времени"""
    history = load_accuracy_history()
    history.sort(key=lambda x: (x.get("created_at", ""), x.get("session_id", "")))
    return history

def get_output_schedule_info(session_dir: Path):
    """
    Возвращает путь к итоговому расписанию и его формат.

    format = "wide" -> timetable_by_teachers_raw.xlsx
    format = "row"  -> schedule_with_teachers.xlsx

    Для выгрузки индивидуального расписания преподавателя приоритетнее wide-формат,
    потому что он совпадает с общим итоговым расписанием по структуре.
    """
    wide_path = session_dir / "timetable_by_teachers_raw.xlsx"
    if wide_path.exists():
        return wide_path, "wide"

    row_path = session_dir / "schedule_with_teachers.xlsx"
    if row_path.exists():
        return row_path, "row"

    return None, None


def extract_teachers_from_output(session_dir: Path) -> list[str]:
    """
    Получает список преподавателей из итогового файла расписания.
    """
    out_path, fmt = get_output_schedule_info(session_dir)
    if out_path is None:
        return []

    df = pd.read_excel(out_path).fillna("")

    if fmt == "row":
        if "Преподаватель" not in df.columns:
            return []
        teachers = (
            df["Преподаватель"]
            .astype(str)
            .str.strip()
        )
        teachers = [t for t in teachers.unique().tolist() if t]
        teachers.sort()
        return teachers

    # wide format: timetable_by_teachers_raw.xlsx
    fixed_cols = {"День недели", "Пара", "Время", "week_type", "Тип недели"}
    teachers = []
    for col in df.columns:
        col_name = str(col).strip()
        if not col_name:
            continue
        if col_name in fixed_cols:
            continue
        if col_name.startswith("Unnamed:"):
            continue
        teachers.append(col_name)

    teachers = sorted(set(teachers))
    return teachers

def safe_filename(value: str) -> str:
    """
    Делает безопасное имя файла.
    """
    bad_chars = ['\\', '/', ':', '*', '?', '"', '<', '>', '|']
    for ch in bad_chars:
        value = value.replace(ch, "_")
    return value.strip().replace(" ", "_")

@app.route('/')
def index():
    """Главная страница"""
    return render_template('index.html')


@app.route('/unmatched')
def unmatched_page():
    """Страница unmatched"""
    return render_template('unmatched.html')


@app.route('/api/session/new', methods=['POST'])
def api_session_new():
    """Создание новой сессии"""
    session_id, session_dir = create_session()
    set_current_session(session_id)
    return jsonify({"ok": True, "session": session_id})


@app.route('/api/session/status')
def api_session_status():
    """Статус текущей сессии"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"has_session": False})

    return jsonify({
        "has_session": True,
        "session": session_id,
        "has_run": (session_dir / "run.xlsx").exists(),
        "has_sched": (session_dir / "sched.xlsx").exists(),
        "has_unmatched": (session_dir / "unmatched_slots.xlsx").exists(),
        "has_output": (session_dir / "timetable_by_teachers.xlsx").exists(),
    })


@app.route('/api/upload', methods=['POST'])
def api_upload():
    """Загрузка файлов"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        logger.error("Попытка загрузки без сессии")
        return jsonify({"error": "no session, create new session first"}), 400

    ftype = (request.form.get("type") or "").strip()
    if ftype not in ("run", "sched"):
        logger.error(f"Неверный тип файла: {ftype}")
        return jsonify({"error": "type must be run or sched"}), 400

    file = request.files.get("file")
    if not file:
        logger.error("Файл не передан")
        return jsonify({"error": "file is required"}), 400

    if not file.filename.endswith(('.xlsx', '.xls')):
        logger.error(f"Неверное расширение файла: {file.filename}")
        return jsonify({"error": "file must be .xlsx or .xls"}), 400

    out = session_dir / ("run.xlsx" if ftype == "run" else "sched.xlsx")
    file.save(out)
    logger.info(f"Файл {ftype} сохранен: {out}")

    return jsonify({"ok": True, "saved": str(out)})


@app.route('/api/build_draft', methods=['POST'])
def api_build_draft():
    """Построение черновика расписания"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        logger.error("Попытка сборки без сессии")
        return jsonify({"error": "no session"}), 400

    run_path = session_dir / "run.xlsx"
    sched_path = session_dir / "sched.xlsx"

    if not run_path.exists():
        logger.error("Файл run не найден")
        return jsonify({"error": "upload run file first"}), 400
    if not sched_path.exists():
        logger.error("Файл sched не найден")
        return jsonify({"error": "upload schedule file first"}), 400

    logger.info(f"Запуск сборки для сессии {session_id}")

    mappings_path = get_session_mappings_path(session_dir)

    try:
        bundle = build_timetable_bundle(
            run_path=run_path,
            sched_path=sched_path,
            out_dir=session_dir,
            mappings_path=mappings_path,
        )

        logger.info("Сборка завершена успешно")
        return jsonify({
            "ok": True,
            "out_dir": str(session_dir),
            "stats": bundle.get("stats", {}),
            "files": bundle.get("files", {}),
        })
    except Exception as e:
        logger.error(f"Ошибка при сборке: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/api/unmatched')
def api_unmatched():
    """Получение unmatched слотов"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        logger.error("Попытка получить unmatched без сессии")
        return jsonify({"error": "no session"}), 400

    unmatched_path = session_dir / "unmatched_slots.xlsx"
    if not unmatched_path.exists():
        logger.info(f"Файл unmatched не найден: {unmatched_path}")
        return jsonify({"count": 0, "rows": []})

    try:
        df = pd.read_excel(unmatched_path).fillna("").reset_index(drop=True)

        rows = []
        for i, r in df.iterrows():
            rows.append({
                "id": int(i),
                "day": str(r.get("День недели", "")),
                "pair": str(r.get("Пара", "")),
                "time": str(r.get("Время", "")),
                "group": str(r.get("Учебная группа", "")),
                "disc_key": str(r.get("disc_key", "")),
                "kind": str(r.get("Вид_занятия_норм", "")),
                "room": str(r.get("Аудитория", "")),
            })

        logger.info(f"Загружено {len(rows)} unmatched слотов")
        return jsonify({"count": len(rows), "rows": rows})
    except Exception as e:
        logger.error(f"Ошибка при чтении unmatched: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/api/candidates')
def api_candidates():
    """Получение кандидатов для слота"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    slot_id = request.args.get("slot_id", None)
    if slot_id is None:
        return jsonify({"error": "slot_id is required"}), 400

    try:
        slot_id = int(slot_id)
    except Exception:
        return jsonify({"error": "slot_id must be int"}), 400

    unmatched_path = session_dir / "unmatched_slots.xlsx"
    un_expanded_path = session_dir / "un_svodnaya_expanded.xlsx"

    if not unmatched_path.exists():
        return jsonify({"error": "no unmatched file, build draft first"}), 400
    if not un_expanded_path.exists():
        return jsonify({"error": "no un_svodnaya_expanded.xlsx, build draft first"}), 400

    try:
        dfu = pd.read_excel(unmatched_path).fillna("").reset_index(drop=True)
        if slot_id < 0 or slot_id >= len(dfu):
            return jsonify({"error": "slot_id out of range"}), 400

        r = dfu.iloc[slot_id]
        from core.candidates import Slot, build_candidates

        slot = Slot(
            group=str(r.get("Учебная группа", "")).strip(),
            disc_key=str(r.get("disc_key", "")).strip(),
            kind=str(r.get("Вид_занятия_норм", "")).strip(),
        )

        un_expanded = pd.read_excel(un_expanded_path)
        cands = build_candidates(un_expanded, slot, top_n=10, min_score=0.15)

        return jsonify({
            "slot_id": slot_id,
            "slot": {"group": slot.group, "disc_key": slot.disc_key, "kind": slot.kind},
            "candidates": cands,
        })
    except Exception as e:
        logger.error(f"Ошибка при получении кандидатов: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/api/mapping', methods=['POST'])
def api_mapping():
    """Сохранение маппинга"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    data = request.get_json(silent=True) or {}
    slot = data.get("slot", {})
    teacher = (data.get("teacher") or "").strip()

    if not isinstance(slot, dict):
        return jsonify({"error": "slot must be object"}), 400
    if teacher == "":
        return jsonify({"error": "teacher is required"}), 400

    when = {
        "group": (slot.get("group") or "").strip(),
        "disc_key": (slot.get("disc_key") or "").strip(),
        "kind": (slot.get("kind") or "").strip(),
    }

    if when["group"] == "" or when["disc_key"] == "" or when["kind"] == "":
        return jsonify({"error": "slot.group/slot.disc_key/slot.kind required"}), 400

    mappings_path = get_session_mappings_path(session_dir)
    add_rule(mappings_path, when=when, assign={"teacher": teacher})

    logger.info(f"Сохранен маппинг: {when} -> {teacher}")
    return jsonify({"ok": True})


@app.route('/api/rebuild', methods=['POST'])
def api_rebuild():
    """Пересборка с учетом новых маппингов"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    run_path = session_dir / "run.xlsx"
    sched_path = session_dir / "sched.xlsx"

    if not run_path.exists() or not sched_path.exists():
        return jsonify({"error": "upload run and sched first"}), 400

    mappings_path = get_session_mappings_path(session_dir)

    try:
        bundle = build_timetable_bundle(
            run_path=run_path,
            sched_path=sched_path,
            out_dir=session_dir,
            mappings_path=mappings_path,
        )

        return jsonify({
            "ok": True,
            "stats": bundle.get("stats", {}),
            "files": bundle.get("files", {}),
        })

    except PermissionError:
        logger.error("Ошибка при пересборке: файл timetable_by_teachers.xlsx открыт", exc_info=True)
        return jsonify({
            "error": "Не удалось пересобрать расписание: закройте timetable_by_teachers.xlsx в Excel и повторите попытку."
        }), 409

    except Exception as e:
        logger.error(f"Ошибка при пересборке: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/download/timetable')
def download_timetable():
    """Скачивание финального расписания"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    p = session_dir / "timetable_by_teachers.xlsx"
    if not p.exists():
        return jsonify({"error": "no output, build draft first"}), 404

    return send_file(
        p,
        as_attachment=True,
        download_name="итоговое_кафедральное_расписание.xlsx"
    )

@app.route('/api/teachers')
def api_teachers():
    """Список преподавателей из итогового расписания"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    teachers = extract_teachers_from_output(session_dir)
    return jsonify({
        "ok": True,
        "teachers": teachers,
    })
@app.route('/download/teacher')
def download_teacher():
    """Скачивание индивидуального расписания преподавателя"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    teacher = (request.args.get("name") or "").strip()
    if not teacher:
        return jsonify({"error": "teacher name is required"}), 400

    out_path, fmt = get_output_schedule_info(session_dir)
    if out_path is None:
        return jsonify({"error": "no output, build draft first"}), 404

    try:
        df = pd.read_excel(out_path).fillna("")

        if fmt == "row":
            if "Преподаватель" not in df.columns:
                return jsonify({"error": "column 'Преподаватель' not found"}), 500

            df_teacher = df[df["Преподаватель"].astype(str).str.strip() == teacher].copy()

            if df_teacher.empty:
                return jsonify({"error": f"teacher '{teacher}' not found"}), 404

            export_path = session_dir / f"teacher_{safe_filename(teacher)}.xlsx"
            df_teacher.to_excel(export_path, index=False)

            return send_file(
                export_path,
                as_attachment=True,
                download_name=f"расписание_{teacher}.xlsx"
            )

        if teacher not in df.columns:
            return jsonify({"error": f"teacher '{teacher}' not found"}), 404

        preferred_fixed = ["week_type", "Тип недели", "День недели", "Пара", "Время"]
        fixed_cols = [c for c in preferred_fixed if c in df.columns]

        df_teacher = df[fixed_cols + [teacher]].copy()

        # оставляем только строки, где у преподавателя есть занятие
        teacher_series = df_teacher[teacher].astype(str).str.strip()
        df_teacher = df_teacher[teacher_series != ""].copy()

        if df_teacher.empty:
            return jsonify({"error": f"teacher '{teacher}' has no classes"}), 404

        export_path = session_dir / f"teacher_{safe_filename(teacher)}.xlsx"
        df_teacher.to_excel(export_path, index=False)

        return send_file(
            export_path,
            as_attachment=True,
            download_name=f"расписание_{teacher}.xlsx"
        )

    except Exception as e:
        logger.error(f"Ошибка при скачивании расписания преподавателя: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500
    
@app.route('/api/cleanup', methods=['POST'])
def api_cleanup():
    """Очистка старых сессий (старше 24 часов)"""
    cleaned = 0
    now = datetime.now().timestamp()
    for session_dir in SESSIONS_DIR.glob("*"):
        if session_dir.is_dir():
            if now - session_dir.stat().st_mtime > 24 * 3600:
                shutil.rmtree(session_dir)
                cleaned += 1
                logger.info(f"Удалена старая сессия: {session_dir.name}")
    return jsonify({"ok": True, "cleaned": cleaned})


@app.route('/api/accuracy')
def api_accuracy():
    """API оценки качества генерации"""
    session_id, session_dir = get_current_session()
    if session_dir is None:
        return jsonify({"error": "no session"}), 400

    un_file = session_dir / "un_svodnaya.xlsx"
    gen_file = session_dir / "schedule_with_teachers.xlsx"

    if not un_file.exists() or not gen_file.exists():
        return jsonify({"error": "required files not found"}), 404

    try:
        bundle = compute_accuracy_bundle(un_file, gen_file)
        snapshot = persist_accuracy_snapshot(session_id, bundle)

        history = get_accuracy_progress()
        prev = None
        if len(history) >= 2:
            prev = history[-2] if history[-1]["session_id"] == session_id else history[-1]

        strict_summary = bundle["strict_assignment"]["summary"].fillna(0).to_dict(orient="records")
        compact_summary = bundle["compactness"]["summary"].fillna(0).to_dict(orient="records")
        wrong_details = bundle["strict_assignment"]["wrong_details"].fillna("").to_dict(orient="records")

        delta = None
        if prev:
            delta = {
                "strict_precision": snapshot["strict_precision"] - float(prev.get("strict_precision", 0)),
                "strict_recall": snapshot["strict_recall"] - float(prev.get("strict_recall", 0)),
                "strict_f1": snapshot["strict_f1"] - float(prev.get("strict_f1", 0)),
                "compactness_overall": snapshot["compactness_overall"] - float(prev.get("compactness_overall", 0)),
            }

        return jsonify({
            "ok": True,
            "saved_snapshot": snapshot,
            "delta_vs_previous": delta,
            "strict_assignment": {
                "precision": bundle["strict_assignment"]["precision"],
                "recall": bundle["strict_assignment"]["recall"],
                "f1": bundle["strict_assignment"]["f1"],
                "correct_count": bundle["strict_assignment"]["correct_count"],
                "wrong_count": bundle["strict_assignment"]["wrong_count"],
                "total_count": bundle["strict_assignment"]["total_count"],
                "missing_reference_count": bundle["strict_assignment"]["missing_reference_count"],
                "by_teacher": strict_summary,
                "wrong_details": wrong_details,
            },
            "compactness": {
                "overall_score": bundle["compactness"]["overall_score"],
                "by_teacher": compact_summary,
            },
        })
    except Exception as e:
        logger.error(f"Ошибка при вычислении accuracy api: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/api/accuracy/history')
def api_accuracy_history():
    """История метрик качества"""
    try:
        history = get_accuracy_progress()
        return jsonify({
            "ok": True,
            "count": len(history),
            "history": history,
        })
    except Exception as e:
        logger.error(f"Ошибка при получении истории accuracy: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route('/accuracy_view/<session_id>')
def accuracy_view(session_id):
    """HTML-страница с оценкой качества"""
    session_dir = SESSIONS_DIR / session_id
    if not session_dir.exists():
        return f"Сессия {session_id} не найдена", 404

    un_file = session_dir / "un_svodnaya.xlsx"
    gen_file = session_dir / "schedule_with_teachers.xlsx"

    if not un_file.exists() or not gen_file.exists():
        return "Необходимые файлы не найдены в сессии", 404

    try:
        bundle = compute_accuracy_bundle(un_file, gen_file)

        # сохраняем снапшот в JSON-историю
        persist_accuracy_snapshot(session_id, bundle)

        strict = bundle.get("strict_assignment", {})
        compactness = bundle.get("compactness", {})
        conflicts = bundle.get("conflicts", {})

        strict_summary_df = strict.get("summary", pd.DataFrame())
        strict_wrong_df = strict.get("wrong_details", pd.DataFrame())
        compact_summary_df = compactness.get("summary", pd.DataFrame())
        conflicts_df = conflicts.get("details", pd.DataFrame())

        strict_precision = float(strict.get("precision", 0.0) or 0.0)
        strict_recall = float(strict.get("recall", 1.0) or 1.0)
        strict_f1 = float(strict.get("f1", 0.0) or 0.0)
        compactness_overall = float(compactness.get("overall_score", 0.0) or 0.0)
        overall_score = float(bundle.get("overall_quality", 0.0) or 0.0)

        total_pairs = int(strict.get("total_count", 0) or 0)
        correct_pairs = int(strict.get("correct_count", 0) or 0)
        wrong_pairs = int(strict.get("wrong_count", 0) or 0)
        conflicts_count = int(conflicts.get("count", 0) or 0)

        errors_by_type = strict.get("errors_by_type", {}) or {}

        teacher_perf = []
        compact_map = {}

        if isinstance(compact_summary_df, pd.DataFrame) and len(compact_summary_df) > 0:
            compact_map = {
                str(r.get("teacher", "")).strip(): {
                    "active_days": int(r.get("active_days", 0) or 0),
                    "one_slot_days": int(r.get("one_slot_days", 0) or 0),
                    "gaps": int(r.get("gaps", 0) or 0),
                    "window_density": float(r.get("window_density", 0) or 0),
                    "compactness_score": float(r.get("compactness_score", 0) or 0),
                }
                for _, r in compact_summary_df.iterrows()
            }

        if isinstance(strict_summary_df, pd.DataFrame) and len(strict_summary_df) > 0:
            for _, r in strict_summary_df.iterrows():
                teacher_name = str(r.get("Преподаватель", "")).strip()
                cinfo = compact_map.get(teacher_name, {})
                teacher_perf.append({
                    "name": teacher_name,
                    "total_hours": int(r.get("total", 0) or 0),
                    "correct": int(r.get("correct", 0) or 0),
                    "errors": int(r.get("wrong", 0) or 0),
                    "precision": float(r.get("precision", 0) or 0),
                    "days_worked": cinfo.get("active_days", 0),
                    "one_slot_days": cinfo.get("one_slot_days", 0),
                    "gaps": cinfo.get("gaps", 0),
                    "window_density": cinfo.get("window_density", 0.0),
                    "compactness_score": cinfo.get("compactness_score", 0.0),
                })

        teacher_perf = sorted(
            teacher_perf,
            key=lambda x: (x["precision"], -x["errors"], x["total_hours"]),
            reverse=True
        )

        conflict_rows = []
        if isinstance(conflicts_df, pd.DataFrame) and len(conflicts_df) > 0:
            for _, r in conflicts_df.iterrows():
                conflict_rows.append({
                    "teacher": str(r.get("Преподаватель", r.get("teacher", ""))).strip(),
                    "day": str(r.get("День недели", r.get("day", ""))).strip(),
                    "pair": str(r.get("Пара", r.get("pair", ""))).strip(),
                    "time": str(r.get("Время", r.get("time", ""))).strip(),
                })

        worst_matches = []
        if isinstance(strict_wrong_df, pd.DataFrame) and len(strict_wrong_df) > 0:
            for _, r in strict_wrong_df.head(100).iterrows():
                worst_matches.append({
                    "teacher_actual": str(r.get("teacher", "")).strip(),
                    "group": str(r.get("group", "")).strip(),
                    "disc": str(r.get("disc_key", "")).strip(),
                    "kind": str(r.get("kind", "")).strip(),
                    "day": str(r.get("day", "")).strip(),
                    "pair": str(r.get("pair", "")).strip(),
                    "error_type": str(r.get("error_type", "")).strip(),
                })

        history = load_accuracy_history()

        history_count = len(history) if history else 1
        delta_f1 = 0.0
        delta_precision = 0.0
        delta_compactness = 0.0

        if len(history) >= 2:
            prev = history[-2]

            prev_f1 = float(prev.get("strict_f1", 0) or 0)
            prev_precision = float(prev.get("strict_precision", 0) or 0)
            prev_compactness = float(prev.get("compactness_overall", 0) or 0)

            delta_f1 = strict_f1 - prev_f1
            delta_precision = strict_precision - prev_precision
            delta_compactness = compactness_overall - prev_compactness

        return render_template(
            "accuracy.html",
            session_id=session_id,
            overall_score=overall_score,
            strict_precision=strict_precision,
            strict_recall=strict_recall,
            strict_f1=strict_f1,
            compactness_overall=compactness_overall,
            total_pairs=total_pairs,
            correct_pairs=correct_pairs,
            wrong_pairs=wrong_pairs,
            conflicts_count=conflicts_count,
            errors_by_type=errors_by_type,
            teacher_performance=teacher_perf,
            conflicts=conflict_rows,
            worst_matches=worst_matches,
            history_count=history_count,
            delta_f1=delta_f1,
            delta_precision=delta_precision,
            delta_compactness=delta_compactness,
        )
    except Exception as e:
        logger.error(f"Ошибка при вычислении оценки: {str(e)}", exc_info=True)
        return str(e), 500


if __name__ == "__main__":
    # Очистка старых сессий при запуске
    now = datetime.now().timestamp()
    for session_dir in SESSIONS_DIR.glob("*"):
        if session_dir.is_dir():
            if now - session_dir.stat().st_mtime > 24 * 3600:
                shutil.rmtree(session_dir)
                logger.info(f"При запуске удалена старая сессия: {session_dir.name}")

    os.environ["PYTHONIOENCODING"] = "utf-8"
    app.run(host="0.0.0.0", port=5000, debug=True)