#!/usr/bin/env python3
"""
Παρακολούθηση προγράμματος αγώνων. Στέλνει μήνυμα στο Telegram ΜΟΝΟ όταν:
  * αλλάξει η ημέρα/ώρα ενός αγώνα (ποδόσφαιρο, μπάσκετ, F1),
  * αναβληθεί/ακυρωθεί/διακοπεί ένας αγώνας,
  * ένας αγώνας εξαφανιστεί από το πρόγραμμα ή προστεθεί νέος αγώνας F1.

Πηγές:  365Scores (ποδόσφαιρο, μπάσκετ, ανεπίσημο)  και  Jolpica-F1 (Φόρμουλα 1, δωρεάν API).

Χρήση:
    python3 fixture_watcher.py                    # κανονική εκτέλεση
    python3 fixture_watcher.py --find 2026-12-02  # πρωταθλήματα Ελλάδας/Κροατίας/Ισραήλ ανά ημέρα

Τα στοιχεία του Telegram διαβάζονται από το αρχείο telegram.env στον ίδιο φάκελο:
    TELEGRAM_BOT_TOKEN=...
    TELEGRAM_CHAT_ID=...

Αρχεία που χρειάζονται για μεταφορά σε νέο μηχάνημα: fixture_watcher.py και telegram.env.
(Το state.json δεν είναι απαραίτητο: αν λείπει, ξαναχτίζεται χωρίς ειδοποιήσεις.)
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# ======================================================================
# ΡΥΘΜΙΣΕΙΣ: εδώ προσθέτεις/αφαιρείς πρωταθλήματα και συνεδρίες F1.
# ======================================================================

# Ποδόσφαιρο και μπάσκετ (365Scores). "sport" είναι football ή basketball.
# Τα IDs βρίσκονται με:  python3 fixture_watcher.py --find 2026-12-02
LEAGUES = [
    {"name": "Super League",                       "sport": "football",   "id": 84},
    {"name": "Κύπελλο Ελλάδας",                    "sport": "football",   "id": 87},
    {"name": "Πρωτάθλημα Κροατίας (HNL)",          "sport": "football",   "id": 158},
    {"name": "Κύπελλο Κροατίας",                   "sport": "football",   "id": 159},
    {"name": "Πρωτάθλημα Ισραήλ (Premier League)", "sport": "football",   "id": 42},
    {"name": "Basket League",                      "sport": "basketball", "id": 85},
]
DAYS_AHEAD = 14      # πόσες ημέρες μπροστά κοιτάμε (1 αίτημα ανά ημέρα και άθλημα)
QUICK_DAYS = 3       # πόσες ημέρες μπροστά κοιτάμε στον γρήγορο έλεγχο (python3 fixture_watcher.py --quick)
PAUSE = 1.5          # δευτερόλεπτα μεταξύ αιτημάτων

# Φόρμουλα 1 (Jolpica-F1). Για να μην παρακολουθείς κάποια συνεδρία, σβήσε τη γραμμή της.
F1_ENABLED = True
F1_SESSIONS = {
    "Race":             "Αγώνας",
    "Qualifying":       "Κατατακτήριες",
    "Sprint":           "Sprint",
    "SprintQualifying": "Κατατακτήριες Sprint",
    "FirstPractice":    "Ελεύθερες δοκιμές 1",
    "SecondPractice":   "Ελεύθερες δοκιμές 2",
    "ThirdPractice":    "Ελεύθερες δοκιμές 3",
}

# ======================================================================
# Τεχνικά στοιχεία (συνήθως δεν αλλάζουν)
# ======================================================================
SPORT_IDS = {"football": 1, "basketball": 2}
TZ = "Europe/Athens"
LOCAL_TZ = ZoneInfo(TZ)
API_URL = "https://webws.365scores.com/web/games/allscores/"
F1_URL = "https://api.jolpi.ca/ergast/f1/{year}.json"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.365scores.com/",
    "Origin": "https://www.365scores.com",
}
STATE_FILE = Path(__file__).with_name("state.json")
DATE_FMT = "%Y-%m-%d %H:%M"
DAY_NAMES = ["Δευτέρα", "Τρίτη", "Τετάρτη", "Πέμπτη", "Παρασκευή", "Σάββατο", "Κυριακή"]


def load_env_file():
    """Διαβάζει το telegram.env από τον ίδιο φάκελο, αν υπάρχει (δουλεύει και με αρχεία των Windows)."""
    path = Path(__file__).with_name("telegram.env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ[key.strip()] = value.strip().strip("'\"")


load_env_file()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Healthchecks.io: "σήμα ζωής" στο τέλος κάθε εκτέλεσης. Αν θες να το κλείσεις, άφησε το URL κενό ("").
# Μπορεί να οριστεί και στο telegram.env ως HEALTHCHECKS_URL=...
HEALTHCHECKS_URL = os.environ.get("HEALTHCHECKS_URL", "")


# ----------------------------------------------------------------------
# Βοηθητικά
# ----------------------------------------------------------------------
def fmt_date(value):
    try:
        dt = datetime.strptime(value, DATE_FMT)
    except (TypeError, ValueError):
        return "Δεν έχει οριστεί"
    return f"{DAY_NAMES[dt.weekday()]} {dt:%d/%m/%Y %H:%M}"


def classify(status):
    """Μετατρέπει το κείμενο κατάστασης του site σε κατηγορία."""
    s = (status or "").lower()
    if "postpon" in s:
        return "postponed"
    if "cancel" in s or "abandon" in s:
        return "cancelled"
    if "suspend" in s or "interrupt" in s:
        return "suspended"
    return None


def send_telegram(text):
    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text},
        timeout=30,
    )
    r.raise_for_status()


def notify(text):
    """Στέλνει μήνυμα. Επιστρέφει True αν στάλθηκε, αλλιώς False (και συνεχίζει)."""
    try:
        send_telegram(text)
        return True
    except Exception as exc:
        print(f"[ΣΦΑΛΜΑ Telegram] {exc}")
        return False


def report_error(state, key, text):
    """Ειδοποίηση σφάλματος μία φορά ανά διαφορετικό σφάλμα."""
    if state["errors"].get(key) != text:
        if notify(f"⚠️ Πρόβλημα στη λήψη προγράμματος ({key})\n{text}"):
            state["errors"][key] = text


def send_healthchecks_ping():
    """Σήμα ζωής προς το Healthchecks.io. Αν αποτύχει, δεν επηρεάζει τίποτα άλλο."""
    if not HEALTHCHECKS_URL:
        return
    try:
        requests.get(HEALTHCHECKS_URL, timeout=10)
        print("Στάλθηκε το σήμα ζωής στο Healthchecks.io.")
    except Exception as exc:
        print(f"Αποτυχία αποστολής σήματος ζωής: {exc}")


# ----------------------------------------------------------------------
# Ποδόσφαιρο και μπάσκετ (365Scores)
# ----------------------------------------------------------------------
def fetch_day(sport, day):
    """Λήψη μίας ημέρας. Επαναλαμβάνει έως 3 φορές σε timeout, πρόβλημα σύνδεσης ή σφάλμα 429/5xx,
    ώστε ένα στιγμιαίο πρόβλημα να μη σου στέλνει μήνυμα σφάλματος."""
    d = f"{day:%d/%m/%Y}"
    last_exc = None
    for attempt, wait in enumerate((5, 15, 0), start=1):
        try:
            r = requests.get(
                API_URL,
                params={"appTypeId": 5, "langId": 1, "timezoneName": TZ,
                        "startDate": d, "endDate": d,
                        "sports": SPORT_IDS[sport], "showOdds": "false"},
                headers=HEADERS,
                timeout=45,
            )
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()  # άλλα σφάλματα (π.χ. 403) δεν επαναλαμβάνονται
            return r.json()
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
        except requests.HTTPError as exc:
            if exc.response is None or not (exc.response.status_code == 429
                                            or exc.response.status_code >= 500):
                raise
            last_exc = exc
        if wait:
            print(f"[ΕΠΑΝΑΛΗΨΗ] {sport} {day}: προσπάθεια {attempt} απέτυχε, νέα προσπάθεια σε {wait}s")
            time.sleep(wait)
    raise last_exc


def parse_game(g, league):
    start = datetime.fromisoformat(g["startTime"]).astimezone(LOCAL_TZ)
    return {
        "league": league["id"],
        "sport": league["sport"],
        "date": start.strftime(DATE_FMT),
        "status": g.get("statusText") or "",
        "home": g.get("homeCompetitor", {}).get("name", "?"),
        "away": g.get("awayCompetitor", {}).get("name", "?"),
    }


def build_message(league, old, new):
    title = f"{league['name']}: {new['home']} - {new['away']}"
    old_kind, new_kind = classify(old["status"]), classify(new["status"])
    date_changed = old["date"] != new["date"]

    if new_kind and new_kind != old_kind:
        if new_kind == "postponed":
            if date_changed:
                return (f"⚠️ Αναβολή αγώνα\n{title}\n"
                        f"Παλιά: {fmt_date(old['date'])}\nΝέα: {fmt_date(new['date'])}\n"
                        f"Κατάσταση: {new['status']}")
            return (f"⚠️ Αναβολή αγώνα\n{title}\n"
                    f"Προηγούμενη ημερομηνία: {fmt_date(old['date'])}\n"
                    f"Κατάσταση: {new['status']} (νέα ημερομηνία δεν έχει ανακοινωθεί)")
        if new_kind == "cancelled":
            return (f"❌ Ακύρωση αγώνα\n{title}\n"
                    f"Προγραμματισμένη ημερομηνία: {fmt_date(old['date'])}\n"
                    f"Κατάσταση: {new['status']}")
        return (f"⏸️ Διακοπή αγώνα\n{title}\n"
                f"Ημερομηνία: {fmt_date(new['date'])}\n"
                f"Κατάσταση: {new['status']}")

    if date_changed:
        extra = "\nΟ αγώνας έχει οριστεί ξανά μετά από αναβολή." if old_kind == "postponed" else ""
        return (f"🔄 Αλλαγή ώρας/ημέρας αγώνα\n{title}\n"
                f"Παλιά: {fmt_date(old['date'])}\n"
                f"Νέα: {fmt_date(new['date'])}{extra}")
    return None


def run_sports(state, now, days=DAYS_AHEAD, check_missing=True):
    sent = 0
    today = now.date()
    soon = (now + timedelta(days=1)).strftime(DATE_FMT)
    window_end = (now + timedelta(days=days - 1)).strftime(DATE_FMT)

    for sport in SPORT_IDS:
        wanted = {l["id"]: l for l in LEAGUES if l["sport"] == sport}
        if not wanted:
            continue

        current = {}
        complete = True
        error = None
        for i in range(days + 1):
            day = today + timedelta(days=i)
            try:
                data = fetch_day(sport, day)
            except Exception as exc:
                complete, error = False, f"{type(exc).__name__}: {exc}"
                print(f"[ΣΦΑΛΜΑ] {sport} {day}: {error}")
                break
            for g in data.get("games", []):
                league = wanted.get(g.get("competitionId"))
                if league and g.get("startTime"):
                    current[f"{sport}:{g['id']}"] = parse_game(g, league)
            time.sleep(PAUSE)

        if complete:
            state["errors"].pop(sport, None)
        else:
            report_error(state, sport, error)

        for mid, new in current.items():
            old = state["matches"].get(mid)
            league = wanted[new["league"]]
            if old:
                msg = build_message(league, old, new)
                if msg:
                    if notify(msg):
                        sent += 1
                    else:
                        continue  # θα ξαναδοκιμάσει στην επόμενη εκτέλεση
            state["matches"][mid] = new

        # Αγώνας που εξαφανίστηκε από το πρόγραμμα (μόνο όταν διαβάστηκαν όλες οι ημέρες).
        # Στον γρήγορο έλεγχο παραλείπεται: ένας αγώνας που απλώς μετακινήθηκε εκτός του στενού
        # παραθύρου θα εμφανιζόταν λάθος ως εξαφανισμένος. Τον ελέγχει ο πλήρης έλεγχος.
        if complete and check_missing:
            active = {n["league"] for n in current.values()}
            for mid, old in list(state["matches"].items()):
                if (old["sport"] == sport and old["league"] in active and mid not in current
                        and soon < old["date"] < window_end):
                    league = wanted[old["league"]]
                    if notify(f"❓ Αγώνας εκτός προγράμματος\n"
                              f"{league['name']}: {old['home']} - {old['away']}\n"
                              f"Τελευταία γνωστή ημερομηνία: {fmt_date(old['date'])}\n"
                              f"Ο αγώνας δεν εμφανίζεται πλέον. Πιθανή αναβολή ή αλλαγή."):
                        sent += 1
                        del state["matches"][mid]

        print(f"[{'OK' if complete else 'ΜΕΡΙΚΟ'}] {sport}: {len(current)} αγώνες στα πρωταθλήματά σου")
    return sent


# ----------------------------------------------------------------------
# Φόρμουλα 1 (Jolpica-F1)
# ----------------------------------------------------------------------
def f1_to_local(date, time_):
    """Οι ώρες του API είναι UTC. Επιστρέφει ώρα Ελλάδας ή None αν λείπει η ώρα."""
    if not date or not time_:
        return None
    dt = datetime.strptime(f"{date} {time_.rstrip('Z')[:5]}", "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ).strftime(DATE_FMT)


def fetch_f1(year):
    r = requests.get(F1_URL.format(year=year), params={"limit": 100},
                     headers={"User-Agent": "fixture-watcher/1.0"}, timeout=30)
    r.raise_for_status()
    races = r.json()["MRData"]["RaceTable"]["Races"]
    out = {}
    for race in races:
        name = race["raceName"]
        for session, label in F1_SESSIONS.items():
            src = race if session == "Race" else race.get(session)
            if not src:
                continue
            date = f1_to_local(src.get("date"), src.get("time"))
            if not date:
                continue
            out[f"f1:{year}:{name}:{session}"] = {
                "league": 0, "sport": "f1", "season": year, "session": session,
                "date": date, "status": "", "home": name, "away": label,
            }
    return out


def run_f1(state, now):
    sent = 0
    now_str = now.strftime(DATE_FMT)
    soon = (now + timedelta(days=1)).strftime(DATE_FMT)

    for year in (now.year, now.year + 1):  # και η επόμενη χρονιά, όταν ανακοινωθεί
        key_err = f"F1 {year}"
        try:
            current = fetch_f1(year)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            print(f"[ΣΦΑΛΜΑ] F1 {year}: {err}")
            report_error(state, key_err, err)
            continue
        state["errors"].pop(key_err, None)

        had_records = any(k.startswith(f"f1:{year}:") for k in state["matches"])

        for key, new in current.items():
            old = state["matches"].get(key)
            if old:
                if old["date"] != new["date"] and old["date"] > now_str:
                    if notify(f"🏎️ Αλλαγή ώρας/ημέρας F1\n{new['home']}: {new['away']}\n"
                              f"Παλιά: {fmt_date(old['date'])}\nΝέα: {fmt_date(new['date'])}"):
                        sent += 1
                    else:
                        continue
            elif had_records and new["session"] == "Race" and new["date"] > now_str:
                if notify(f"🆕 Νέος αγώνας στο πρόγραμμα F1\n{new['home']}\n"
                          f"Ημερομηνία: {fmt_date(new['date'])}"):
                    sent += 1
                else:
                    continue
            state["matches"][key] = new

        # Αγώνας που εξαφανίστηκε από το πρόγραμμα (π.χ. ακύρωση). Μόνο αν το API επέστρεψε δεδομένα.
        if current:
            for key, old in list(state["matches"].items()):
                if (old.get("sport") == "f1" and old.get("season") == year
                        and old.get("session") == "Race" and key not in current
                        and old["date"] > soon):
                    if notify(f"❌ Αγώνας F1 εκτός προγράμματος\n{old['home']}\n"
                              f"Τελευταία γνωστή ημερομηνία: {fmt_date(old['date'])}\n"
                              f"Δεν εμφανίζεται πλέον στο πρόγραμμα. Πιθανή ακύρωση ή αλλαγή."):
                        sent += 1
                        for k in [k for k, v in state["matches"].items()
                                  if v.get("sport") == "f1" and v.get("season") == year
                                  and v.get("home") == old["home"]]:
                            del state["matches"][k]

        print(f"[OK] F1 {year}: {len(current)} συνεδρίες")
        time.sleep(1)
    return sent


# ----------------------------------------------------------------------
# Κατάσταση και κύρια εκτέλεση
# ----------------------------------------------------------------------
def load_state():
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        state.setdefault("matches", {})
        state.setdefault("errors", {})
        return state
    return {"matches": {}, "errors": {}}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def acquire_lock():
    """Αποτρέπει δύο εκτελέσεις ταυτόχρονα (π.χ. χειροκίνητη την ώρα του cron), που θα έγραφαν
    πάνω στο ίδιο state.json. Δουλεύει σε Linux/Raspberry Pi. Σε Windows παραλείπεται."""
    try:
        import fcntl
    except ImportError:
        return None
    lock_file = open(Path(__file__).with_name("watcher.lock"), "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Τρέχει ήδη άλλη εκτέλεση του script. Δοκίμασε ξανά σε ένα λεπτό.")
    return lock_file  # πρέπει να μείνει ανοιχτό μέχρι το τέλος


def run(quick=False):
    for var, val in (("TELEGRAM_BOT_TOKEN", BOT_TOKEN), ("TELEGRAM_CHAT_ID", CHAT_ID)):
        if not val:
            sys.exit(f"Λείπει η μεταβλητή {var} (έλεγξε το αρχείο telegram.env)")

    lock = acquire_lock()  # noqa: F841
    state = load_state()
    first_run = not state["matches"]
    now = datetime.now(LOCAL_TZ).replace(tzinfo=None)

    if quick:
        # Γρήγορος έλεγχος: μόνο οι επόμενες ημέρες, χωρίς F1 και χωρίς έλεγχο εξαφάνισης αγώνα
        print(f"Γρήγορος έλεγχος ({QUICK_DAYS} ημέρες μπροστά)")
        sent = run_sports(state, now, days=QUICK_DAYS, check_missing=False)
    else:
        sent = run_sports(state, now)
        if F1_ENABLED:
            sent += run_f1(state, now)

    # Καθαρισμός παλιών αγώνων ώστε το αρχείο να μη μεγαλώνει
    old_cutoff = (now - timedelta(days=3)).strftime(DATE_FMT)
    state["matches"] = {m: v for m, v in state["matches"].items() if v["date"] >= old_cutoff}

    save_state(state)
    if first_run:
        print("Πρώτη εκτέλεση: καταγράφηκαν οι αγώνες, δεν στάλθηκαν ειδοποιήσεις.")
    print(f"Στάλθηκαν {sent} ειδοποιήσεις.")
    if not quick:
        send_healthchecks_ping()  # μόνο ο πλήρης έλεγχος στέλνει σήμα ζωής


def find(day_text):
    day = datetime.strptime(day_text, "%Y-%m-%d").date()
    for sport in SPORT_IDS:
        print(f"--- {sport} ---")
        data = fetch_day(sport, day)
        countries = {c.get("id"): c.get("name", "") for c in data.get("countries", [])}
        comps = {c.get("id"): c for c in data.get("competitions", [])}
        seen = {}
        for g in data.get("games", []):
            comp = comps.get(g.get("competitionId"), {})
            country = countries.get(comp.get("countryId"), "")
            if country.lower() in {"greece", "croatia", "israel"}:
                seen[g["competitionId"]] = f"{country} / {g.get('competitionDisplayName') or comp.get('name')}"
        for cid, name in sorted(seen.items(), key=lambda x: x[1]):
            print(f"{cid:>6}  {name}")
        time.sleep(PAUSE)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--find":
        find(sys.argv[2])
    else:
        run(quick="--quick" in sys.argv)
