import os
import time
import math
import re
import unicodedata
from datetime import datetime
import requests
from flask import Flask, request, render_template_string

app = Flask(__name__)

API_BASE = "https://api.football-data.org/v4"
API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()

# Ücretsiz football-data.org planında yaygın desteklenen ligler
AUTO_LEAGUES = [
    "PL",   # Premier League
    "PD",   # La Liga
    "BL1",  # Bundesliga
    "SA",   # Serie A
    "FL1",  # Ligue 1
    "DED",  # Eredivisie
    "PPL",  # Primeira Liga
    "ELC",  # Championship
    "BSA",  # Brasileirão
    "CL",   # Champions League
]

CACHE_TTL_SECONDS = 300
REQUEST_DELAY_SECONDS = 6.5
_CACHE = {}

HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Maç Analiz & Karar Panosu</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: Arial, sans-serif;
      background: #0d1321;
      color: #f1f5f9;
    }
    .container {
      max-width: 680px;
      margin: 0 auto;
    }
    .card {
      background: #162033;
      border: 1px solid #263552;
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 16px;
    }
    h1 {
      margin: 0 0 14px 0;
      font-size: 20px;
    }
    label {
      display: block;
      font-size: 12px;
      color: #94a3b8;
      margin-bottom: 6px;
      text-transform: uppercase;
    }
    input {
      width: 100%;
      padding: 11px 12px;
      border-radius: 8px;
      border: 1px solid #334155;
      background: #0f172a;
      color: #f8fafc;
      font-size: 15px;
      margin-bottom: 12px;
    }
    .row {
      display: flex;
      gap: 10px;
    }
    .col {
      flex: 1;
    }
    button {
      width: 100%;
      padding: 13px;
      border: none;
      border-radius: 8px;
      background: #16a34a;
      color: #ffffff;
      font-size: 16px;
      font-weight: bold;
      cursor: pointer;
    }
    button:hover {
      background: #15803d;
    }
    .error-box {
      background: #450a0a;
      border: 1px solid #dc2626;
      color: #fecaca;
      padding: 12px 14px;
      border-radius: 10px;
      margin-bottom: 16px;
      font-size: 14px;
      word-break: break-word;
    }
    .meta {
      color: #cbd5e1;
      font-size: 13px;
      margin-bottom: 12px;
    }
    .stat {
      background: #0f172a;
      border-left: 4px solid #3b82f6;
      padding: 12px;
      border-radius: 8px;
      margin-bottom: 10px;
    }
    .stat-title {
      font-size: 11px;
      color: #94a3b8;
      text-transform: uppercase;
    }
    .stat-val {
      font-size: 18px;
      font-weight: bold;
      margin-top: 4px;
    }
    .badge {
      display: inline-block;
      background: #14532d;
      color: #86efac;
      padding: 5px 10px;
      border-radius: 6px;
      font-weight: bold;
      font-size: 13px;
      margin-top: 6px;
    }
    .small {
      font-size: 13px;
      color: #cbd5e1;
      line-height: 1.5;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="card">
      <h1>Maç Analiz & Karar Panosu</h1>
      <form method="POST">
        <label for="takim_ikilisi">TAKIM_IKILISI (/ veya - ile)</label>
        <input id="takim_ikilisi" name="takim_ikilisi" type="text"
               value="{{ takim_ikilisi }}" placeholder="Sevilla - real betis" required />

        <div class="row">
          <div class="col">
            <label for="lig_kodu">LIG_KODU (AUTO veya kod)</label>
            <input id="lig_kodu" name="lig_kodu" type="text"
                   value="{{ lig_kodu }}" placeholder="AUTO" />
          </div>
          <div class="col">
            <label for="tarih">TARIH (GG.AA.YYYY veya YYYY-AA-GG)</label>
            <input id="tarih" name="tarih" type="text"
                   value="{{ tarih }}" placeholder="2026-11-21" />
          </div>
        </div>

        <button type="submit">Analiz Et</button>
      </form>
    </div>

    {% if error %}
      <div class="error-box"><strong>Hata:</strong> {{ error }}</div>
    {% endif %}

    {% if result %}
      <div class="card">
        <h2 style="margin:0 0 8px 0; font-size:18px;">
          A: {{ result.home_team }} <span style="color:#94a3b8; font-size:14px;">vs</span> B: {{ result.away_team }}
        </h2>
        <div class="meta">
          Lig: {{ result.league }} | Hafta: {{ result.matchday }} | Tarih: {{ result.date }}
        </div>

        <div class="stat">
          <div class="stat-title">EV SAHİBİ PUAN</div>
          <div class="stat-val" style="color:#60a5fa;">{{ result.home_score }}</div>
        </div>

        <div class="stat" style="border-left-color:#eab308;">
          <div class="stat-title">BERABERLİK BAZ</div>
          <div class="stat-val">100.0</div>
        </div>

        <div class="stat" style="border-left-color:#22c55e;">
          <div class="stat-title">DEPLASMAN PUAN</div>
          <div class="stat-val" style="color:#4ade80;">{{ result.away_score }}</div>
        </div>

        <div class="stat" style="border-left-color:#10b981;">
          <div class="stat-title">TAHMİN</div>
          <div class="small">{{ result.pick_text }}</div>
          <div class="badge">SİNYAL: {{ result.signal }}</div>
        </div>

        <div class="small">
          <strong>Olasılık (Poisson):</strong>
          A: {{ result.home_team }} %{{ result.p_home }} |
          Beraberlik %{{ result.p_draw }} |
          B: {{ result.away_team }} %{{ result.p_away }}<br />
          <strong>Beklenen Gol (xG):</strong> {{ result.xg_home }} - {{ result.xg_away }}
        </div>
      </div>
    {% endif %}
  </div>
</body>
</html>
"""


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"\b(fc|cf|sc|ac|as|cd|ud|rc|sl|ss|fk|sk|bk|afc|cfc|real|atletico)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_date_input(raw_date: str) -> str:
    raw = (raw_date or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw


def split_teams(raw_pair: str):
    parts = re.split(r"\s*(?:/|-|vs\.?)\s*", (raw_pair or "").strip(), maxsplit=1)
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        raise ValueError("Takım ikilisini 'Takım A - Takım B' veya 'Takım A / Takım B' şeklinde gir.")
    return parts[0].strip(), parts[1].strip()


def team_matches(candidate_name: str, query_name: str) -> bool:
    c_norm = normalize_text(candidate_name)
    q_norm = normalize_text(query_name)
    if not c_norm or not q_norm:
        return False
    if c_norm == q_norm or q_norm in c_norm or c_norm in q_norm:
        return True
    q_tokens = [t for t in q_norm.split() if len(t) >= 3]
    c_tokens = set(c_norm.split())
    return bool(q_tokens) and all(t in c_tokens for t in q_tokens)


def api_get(path: str, params: dict = None):
    if not API_KEY:
        raise RuntimeError("FOOTBALL_DATA_API_KEY tanımlı değil.")

    params = params or {}
    cache_key = (path, tuple(sorted(params.items())))
    now = time.time()

    cached = _CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
        return cached["data"]

    headers = {"X-Auth-Token": API_KEY}
    url = f"{API_BASE}{path}"

    for attempt in range(2):
        time.sleep(REQUEST_DELAY_SECONDS)
        resp = requests.get(url, headers=headers, params=params, timeout=20)
        if resp.status_code == 429:
            if attempt == 0:
                time.sleep(8)
                continue
            raise RuntimeError(f"API HTTP 429 ({path}): Too Many Requests")
        if resp.status_code >= 400:
            raise RuntimeError(f"API HTTP {resp.status_code} ({path}): {resp.text[:200]}")

        data = resp.json()
        _CACHE[cache_key] = {"ts": time.time(), "data": data}
        return data

    raise RuntimeError(f"API isteği tamamlanamadı ({path})")


def extract_standings_map(standings_data: dict) -> dict:
    stats_by_team = {}
    for block in standings_data.get("standings", []):
        if block.get("type") == "TOTAL":
            for row in block.get("table", []):
                team = row.get("team", {})
                name = team.get("name", "")
                played = max(1, int(row.get("playedGames", 1) or 1))
                gf = int(row.get("goalsFor", 0) or 0)
                ga = int(row.get("goalsAgainst", 0) or 0)
                pts = int(row.get("points", 0) or 0)
                pos = int(row.get("position", 15) or 15)
                stats_by_team[normalize_text(name)] = {
                    "name": name,
                    "played": played,
                    "gf_pg": gf / played,
                    "ga_pg": ga / played,
                    "ppg": pts / played,
                    "pos": pos,
                }
    return stats_by_team


def find_team_stats(stats_map: dict, team_name: str) -> dict:
    q_norm = normalize_text(team_name)
    for k, v in stats_map.items():
        if k == q_norm or q_norm in k or k in q_norm:
            return v
    for k, v in stats_map.items():
        if team_matches(v.get("name", ""), team_name):
            return v
    return {"name": team_name, "played": 1, "gf_pg": 1.2, "ga_pg": 1.2, "ppg": 1.2, "pos": 12}


def poisson_pmf(k: int, lam: float) -> float:
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def analyze_match(match: dict, standings_data: dict, league_code: str) -> dict:
    home_team = match.get("homeTeam", {}).get("name", "Ev Sahibi")
    away_team = match.get("awayTeam", {}).get("name", "Deplasman")
    matchday = match.get("matchday", "-")
    utc_date = (match.get("utcDate") or "")[:10]

    stats_map = extract_standings_map(standings_data)
    h_stat = find_team_stats(stats_map, home_team)
    a_stat = find_team_stats(stats_map, away_team)

    xg_home = max(0.35, min(3.8, round((h_stat["gf_pg"] + a_stat["ga_pg"]) / 2.0 + 0.15, 2)))
    xg_away = max(0.25, min(3.4, round((a_stat["gf_pg"] + h_stat["ga_pg"]) / 2.0 - 0.10, 2)))

    p_home = 0.0
    p_draw = 0.0
    p_away = 0.0
    for i in range(7):
        pi = poisson_pmf(i, xg_home)
        for j in range(7):
            pj = poisson_pmf(j, xg_away)
            p = pi * pj
            if i > j:
                p_home += p
            elif i == j:
                p_draw += p
            else:
                p_away += p

    total_p = max(1e-9, p_home + p_draw + p_away)
    p_home_pct = round((p_home / total_p) * 100, 1)
    p_draw_pct = round((p_draw / total_p) * 100, 1)
    p_away_pct = round((p_away / total_p) * 100, 1)

    home_score = round(85.0 + (p_home_pct * 0.45) + (h_stat["ppg"] * 6.0), 1)
    away_score = round(85.0 + (p_away_pct * 0.45) + (a_stat["ppg"] * 6.0), 1)

    diff = abs(p_home_pct - p_away_pct)
    if p_home_pct >= p_away_pct + 8:
        pick_text = f"MS: A ({home_team}) | xG Üstünlüğü Ev Sahibi"
    elif p_away_pct >= p_home_pct + 8:
        pick_text = f"MS: B ({away_team}) | xG Üstünlüğü Deplasman"
    else:
        pick_text = "Dengeli Maç | Çifte Şans / Karşılıklı Gol Değerlendir"

    if diff >= 25:
        signal = "GÜÇLÜ"
    elif diff >= 12:
        signal = "ORTA"
    else:
        signal = "DİKKAT"

    return {
        "home_team": home_team,
        "away_team": away_team,
        "league": league_code,
        "matchday": matchday,
        "date": utc_date,
        "home_score": home_score,
        "away_score": away_score,
        "pick_text": pick_text,
        "signal": signal,
        "p_home": p_home_pct,
        "p_draw": p_draw_pct,
        "p_away": p_away_pct,
        "xg_home": xg_home,
        "xg_away": xg_away,
    }


def search_league_for_match(league_code: str, team_a: str, team_b: str, iso_date: str):
    params = {}
    if iso_date:
        params["dateFrom"] = iso_date
        params["dateTo"] = iso_date

    matches_data = api_get(f"/competitions/{league_code}/matches", params=params)
    matches = matches_data.get("matches", [])

    if not matches and iso_date:
        matches_data = api_get(f"/competitions/{league_code}/matches")
        matches = matches_data.get("matches", [])

    for m in matches:
        h_name = m.get("homeTeam", {}).get("name", "")
        a_name = m.get("awayTeam", {}).get("name", "")
        m_date = (m.get("utcDate") or "")[:10]

        pair_ok = (team_matches(h_name, team_a) and team_matches(a_name, team_b)) or (
            team_matches(h_name, team_b) and team_matches(a_name, team_a)
        )
        if not pair_ok:
            continue
        if iso_date and m_date and m_date != iso_date:
            continue

        standings_data = api_get(f"/competitions/{league_code}/standings")
        return analyze_match(m, standings_data, league_code)

    return None


@app.route("/", methods=["GET", "POST"])
def index():
    takim_ikilisi = "Sevilla - real betis"
    lig_kodu = "AUTO"
    tarih = ""
    error = None
    result = None

    if request.method == "POST":
        takim_ikilisi = (request.form.get("takim_ikilisi") or "").strip()
        lig_kodu = (request.form.get("lig_kodu") or "AUTO").strip().strip(",").upper() or "AUTO"
        tarih = (request.form.get("tarih") or "").strip()

        try:
            team_a, team_b = split_teams(takim_ikilisi)
            iso_date = parse_date_input(tarih)

            if lig_kodu == "AUTO":
                for code in AUTO_LEAGUES:
                    found = search_league_for_match(code, team_a, team_b, iso_date)
                    if found:
                        result = found
                        break
                if not result:
                    error = "AUTO modunda taranan liglerde eşleşen maç bulunamadı."
            else:
                result = search_league_for_match(lig_kodu, team_a, team_b, iso_date)
                if not result:
                    error = f"{lig_kodu} liginde eşleşen maç bulunamadı."

        except Exception as exc:
            error = f"RuntimeError -> {exc}"

    return render_template_string(
        HTML_PAGE,
        takim_ikilisi=takim_ikilisi,
        lig_kodu=lig_kodu,
        tarih=tarih,
        error=error,
        result=result,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
