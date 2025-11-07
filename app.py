# app.py — זיהוי העדפת בניין מהסקר + מיפוי/ניקוי עמודות + ראוטי דיבוג

import re
from datetime import date
from urllib.parse import quote

import pandas as pd
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

# -----------------------------
# מזהי גיליונות Google
# -----------------------------
import os

SURVEY_SHEET_ID = os.getenv("SURVEY_SHEET_ID", "1fJhmbWZA-kW-10jjKiu_tdll5dNchyhAvqm9Lzv30Ac")
APTS_SHEET_ID   = os.getenv("APTS_SHEET_ID", "1oVkNKBQxdKsdEVWaTdF_n443_xlzjqDO5j_Gui6eyqs")


SURVEY_SHEET_NAME = "Form_Responses"  # שם הלשונית של תשובות הסקר
APTS_SHEET_NAME   = None               # אם טבלת הדירות בלשונית הראשונה השאר None

# -----------------------------
# אפליקציה + סטטיק
# -----------------------------
app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")

# -----------------------------
# עזר: URL ל-CSV של Google Sheets
# -----------------------------
def gs_to_csv_url(sheet_id: str, sheet_name: str | None = None, gid: int | None = None) -> str:
    if sheet_name:
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&sheet={quote(sheet_name)}"
    if gid is not None:
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv"

def safe_read_csv(urls: list[str]) -> pd.DataFrame:
    last_err = None
    for u in urls:
        try:
            return pd.read_csv(u)
        except Exception as e:
            last_err = e
    raise last_err

# -----------------------------
# זיהוי עמודות בטופס
# -----------------------------
def find_name_col(cols) -> str | None:
    for c in cols:
        s = str(c)
        if ("שם" in s) and ("משפח" in s):
            return c
    for c in cols:
        if str(c).strip() == "שם מלא":
            return c
    return None

def find_rooms_wanted_col(cols) -> str | None:
    for c in cols:
        s = str(c)
        if ("חדר" in s) and (("מחפש" in s) or ("מבוקש" in s) or ("רוצה" in s)):
            return c
    for c in cols:
        s = str(c)
        if ("כמה" in s) and ("חדר" in s):
            return c
    return None

def guess_floor_cols(cols):
    col_min = None
    col_max = None
    for c in cols:
        s = str(c)
        if re.search(r"מינ", s) and re.search(r"(קומ|ביי)", s):
            col_min = c
        if re.search(r"מקס", s) and re.search(r"(קומ|ביי)", s):
            col_max = c
    return col_min, col_max

# ---- חדש: זיהוי עמודות ההעדפה לבניין (צ'קבוקסים בגוגל פורמס) ----
def detect_building_pref_columns(cols):
    """
    מחזיר:
      pref_map: מיפוי {שם_עמודה -> מספר בניין}
      none_cols: רשימת עמודות שמבטאות "אין העדפה"
    עובד גם אם הכותרת כוללת סוגריים/מרובעים, למשל:
      "האם יש העדפה לבניין ספציפי [בניין 1]"
    """
    pref_map = {}
    none_cols = []
    for c in cols:
        s = str(c)
        # "אין העדפה" (כל נוסח שמכיל את שני השורשים האלה)
        if re.search(r"אין", s) and re.search(r"העדפ", s):
            none_cols.append(c)
            continue
        # חיפוש "בניין 1/2/3/4" בתוך שם העמודה
        m = re.search(r"בנ[יי]?ן\s*(\d+)", s)
        if m:
            pref_map[c] = int(m.group(1))
    return pref_map, none_cols

def is_truthy_cell(v) -> bool:
    """
    גוגל פורמס נותן ב־CSV לעתים TRUE/False/ריק.
    כאן כל ערך שאינו ריק/False/0 ייחשב כ'סומן'.
    """
    s = str(v).strip().lower()
    return s not in ("", "false", "0", "nan")

# -----------------------------
# טעינת טופס הלקוחות
# -----------------------------
def load_survey() -> pd.DataFrame:
    urls = [
        gs_to_csv_url(SURVEY_SHEET_ID, SURVEY_SHEET_NAME, None),
        gs_to_csv_url(SURVEY_SHEET_ID, None, 0),
    ]
    df = safe_read_csv(urls)

    name_col = find_name_col(df.columns)
    if not name_col:
        raise ValueError(f"לא נמצאה עמודת שם. כותרות: {list(df.columns)}")
    if name_col != "שם מלא":
        df = df.rename(columns={name_col: "שם מלא"})

    rooms_col = find_rooms_wanted_col(df.columns)
    if rooms_col and rooms_col != "מספר_חדרים_מבוקש":
        df = df.rename(columns={rooms_col: "מספר_חדרים_מבוקש"})

    cmin, cmax = guess_floor_cols(df.columns)
    if cmin and cmin != "קומה_מינ":
        df = df.rename(columns={cmin: "קומה_מינ"})
    if cmax and cmax != "קומה_מקס":
        df = df.rename(columns={cmax: "קומה_מקס"})

    if "מספר_חדרים_מבוקש" in df.columns:
        df["מספר_חדרים_מבוקש"] = (
            df["מספר_חדרים_מבוקש"].astype(str).str.extract(r"(\d+)", expand=False).astype(float)
        )
    for col in ["קומה_מינ", "קומה_מקס"]:
        if col in df.columns:
            df[col] = df[col].astype(str).str.extract(r"(\d+)", expand=False).astype(float)

    # ---- חדש: בנייה של 'בניינים_מועדפים' מתוך הצ'קבוקסים ----
    pref_map, none_cols = detect_building_pref_columns(df.columns)

    def extract_building_prefs(row):
        # אם סומן "אין העדפה" – מחזיר רשימה ריקה (לא נסנן על בניין)
        if any(is_truthy_cell(row.get(c)) for c in none_cols):
            return []
        picks = []
        for col, num in pref_map.items():
            if is_truthy_cell(row.get(col)):
                picks.append(num)
        return picks

    df["בניינים_מועדפים"] = df.apply(extract_building_prefs, axis=1)

    return df

# -----------------------------
# טעינת טבלת הדירות
# -----------------------------
def load_apartments() -> pd.DataFrame:
    """טוען את טבלת הדירות, ממפה שמות (כולל וריאציות), ומחלץ ספרות מתוך טקסטים."""
    urls = [
        gs_to_csv_url(APTS_SHEET_ID, APTS_SHEET_NAME, None),
        gs_to_csv_url(APTS_SHEET_ID, None, 0),
    ]
    df = safe_read_csv(urls)

    # נרמול כותרות: גזירת רווחים והפיכת ריבוי רווחים לרווח אחד
    def normalize_col(s: str) -> str:
        s = str(s).strip()
        s = re.sub(r"\s+", " ", s)
        return s
    df.columns = [normalize_col(c) for c in df.columns]

    # מיפוי ישיר + וריאציות נפוצות
    rename_map = {
        # בעלים
        "שם בעלי הדירה": "שם_בעלים",
        "שם בעל הדירה":  "שם_בעלים",

        # טלפון
        "מספר בעל הדירה": "טלפון_בעלים",
        "טלפון":           "טלפון_בעלים",
        "טלפון נייד":      "טלפון_בעלים",
        "מספר נייד":       "טלפון_בעלים",
        "נייד":            "טלפון_בעלים",

        # חדרים
        "מספר חדרים": "חדרים",

        # בניין / בית
        "מספר בניין": "מספר_בניין",
        "מס' בניין":  "מספר_בניין",
        "מס בניין":   "מספר_בניין",
        "בניין":      "מספר_בניין",
        "בנין":       "מספר_בניין",
        "מספר בית":   "מספר_בניין",
        "מס' בית":    "מספר_בניין",
        "בית":        "מספר_בניין",
        "Building":   "מספר_בניין",
        "Bldg":       "מספר_בניין",
        "House No":   "מספר_בניין",
        "House Number": "מספר_בניין",

        # קומה
        "קומה":          "קומה",
        "מספר קומה":     "קומה",
        "קומה (מספר)":   "קומה",

        # כניסה
        "תאריך כניסה אפשרי": "כניסה_אפשרית",
        "כניסה":             "כניסה_אפשרית",
    }
    for src, dst in rename_map.items():
        if src in df.columns and src != dst:
            df = df.rename(columns={src: dst})

    # אם עדיין חסר — נזהה לפי רג'קס על שם העמודה
    cols = list(df.columns)

    def find_col(regexes):
        for c in cols:
            s = str(c)
            if any(re.search(rx, s, flags=re.IGNORECASE) for rx in regexes):
                return c
        return None

    if "מספר_בניין" not in df.columns:
        c = find_col([r"\bבנ[יי]?ן\b", r"מס\.?\s*בנ[יי]?ן", r"\bבית\b", r"house", r"building", r"\bbldg\b"])
        if c:
            df = df.rename(columns={c: "מספר_בניין"})
    if "קומה" not in df.columns:
        c = find_col([r"\bקומה\b", r"מס\.?\s*קומה", r"\bfloor\b"])
        if c:
            df = df.rename(columns={c: "קומה"})
    if "טלפון_בעלים" not in df.columns:
        c = find_col([r"טלפון", r"נייד", r"סלולר", r"phone", r"mobile", r"\bcell\b"])
        if c:
            df = df.rename(columns={c: "טלפון_בעלים"})

    # תיקון שמות שנשארו עם רווח
    fixups = {
        "מספר בניין": "מספר_בניין",
        "שם בעלי הדירה": "שם_בעלים",
        "מספר בעל הדירה": "טלפון_בעלים",
    }
    for src, dst in fixups.items():
        if src in df.columns and dst not in df.columns:
            df = df.rename(columns={src: dst})

    # ניקוי ערכים
    if "חדרים" in df.columns:
        df["חדרים"] = df["חדרים"].astype(str).str.extract(r"(\d+)", expand=False).astype(float)

    for col in ["קומה", "מספר_בניין"]:
        if col in df.columns:
            df[col] = df[col].astype(str).str.extract(r"(\d+)", expand=False).astype(float)

    if "טלפון_בעלים" in df.columns:
        df["טלפון_בעלים"] = df["טלפון_בעלים"].astype(str).str.strip()

    if "כניסה_אפשרית" in df.columns:
        df["כניסה_אפשרית"] = df["כניסה_אפשרית"].astype(str).str.strip()
        df["כניסה_מתאריך"] = pd.NaT
        patt = r"מי[יי]?ד(י|ית)?"
        m = df["כניסה_אפשרית"].str.contains(patt, na=False)
        df.loc[m, "כניסה_מתאריך"] = pd.to_datetime(date.today())

    return df

# -----------------------------
# סינון וניקוד
# -----------------------------
def hard_filter(apts: pd.DataFrame, prefs: dict) -> pd.DataFrame:
    df = apts.copy()

    # חדרים
    rooms = prefs.get("מספר_חדרים_מבוקש")
    if pd.notna(rooms) and "חדרים" in df.columns:
        df = df[df["חדרים"] == rooms]

    # קומה
    fmin = prefs.get("קומה_מינ")
    fmax = prefs.get("קומה_מקס")
    if "קומה" in df.columns:
        if pd.notna(fmin):
            df = df[df["קומה"] >= fmin]
        if pd.notna(fmax):
            df = df[df["קומה"] <= fmax]

    # ---- חדש: סינון לפי העדפת בניין מהסקר ----
    picks = prefs.get("בניינים_מועדפים", [])
    # אם משום מה הגיע כסטרינג – נמיר לרשימת מספרים
    if isinstance(picks, str):
        picks = [int(x) for x in re.findall(r"\d+", picks)]
    if isinstance(picks, list) and len(picks) > 0 and "מספר_בניין" in df.columns:
        df = df[df["מספר_בניין"].isin(picks)]

    return df

def score_rows(df: pd.DataFrame, prefs: dict) -> pd.DataFrame:
    df = df.copy()
    df["score"] = 0.0

    fmin = prefs.get("קומה_מינ")
    fmax = prefs.get("קומה_מקס")
    if pd.notna(fmin) and pd.notna(fmax) and "קומה" in df.columns:
        mid = (fmin + fmax) / 2
        rng = max(1.0, (fmax - fmin))
        df["score"] += (1 - (df["קומה"] - mid).abs() / rng).clip(lower=0) * 20

    if "כניסה_מתאריך" in df.columns:
        df["score"] += df["כניסה_מתאריך"].apply(
            lambda d: 10 if (pd.notna(d) and d.date() <= date.today()) else 0
        )

    return df.sort_values("score", ascending=False)

def get_person_prefs(survey: pd.DataFrame, name: str) -> dict:
    row = survey[survey["שם מלא"].astype(str).str.strip().str.lower() == name.strip().lower()]
    if row.empty:
        raise ValueError("לא נמצאה תשובה עבור השם שסיפקת")
    return row.iloc[0].to_dict()

# -----------------------------
# ראוטים להצגה
# -----------------------------
@app.get("/", response_class=HTMLResponse)
def home():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/clients")
def list_clients_plain():
    s = load_survey()
    return s["שם מלא"].dropna().unique().tolist()

@app.get("/api/clients")
def list_clients_api():
    s = load_survey()
    return {"clients": s["שם מלא"].dropna().unique().tolist()}

@app.get("/match/{name}")
def match_path(name: str):
    s = load_survey()
    a = load_apartments()
    prefs = get_person_prefs(s, name)
    filt = hard_filter(a, prefs)
    if filt.empty:
        return []
    ranked = score_rows(filt, prefs)
    cols = [c for c in ["שם_בעלים", "טלפון_בעלים", "חדרים", "מספר_בניין", "קומה", "כניסה_אפשרית", "score"]
            if c in ranked.columns]
    return ranked[cols].to_dict(orient="records")

@app.get("/api/match")
def match_query(name: str):
    s = load_survey()
    a = load_apartments()
    prefs = get_person_prefs(s, name)
    filt = hard_filter(a, prefs)
    if filt.empty:
        return {"matches": []}
    ranked = score_rows(filt, prefs)
    cols = [c for c in ["שם_בעלים", "טלפון_בעלים", "חדרים", "מספר_בניין", "קומה", "כניסה_אפשרית", "score"]
            if c in ranked.columns]
    return {"matches": ranked[cols].to_dict(orient="records")}

# -----------------------------
# ראוטי דיבוג
# -----------------------------
@app.get("/debug/apts")
def debug_apts():
    df = load_apartments()
    return {
        "columns": list(df.columns),
        "head": df.head(10).to_dict(orient="records"),
    }

@app.get("/debug/survey")
def debug_survey():
    df = load_survey()
    return {
        "columns": list(df.columns),
        "head": df.head(10).to_dict(orient="records"),
    }
