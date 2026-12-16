import html
import math
import os
import re
import unicodedata
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from flask import Flask, render_template_string, request
import requests

app = Flask(__name__)

API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "6b0a71bd98f343359c26266972effd19")
BASE_URL = "https://api.football-data.org/v4"
AUTO_LEAGUES = ["PL", "PD", "BL1", "SA", "FL1", "DED", "PPL", "ELC", "CL", "EC", "WC"]

SON_N_MAC = 5
FORM_AGIRLIGI = 0.7
EV_YUKSEK_HAT = False
EV_HIZLI_GECIS = True
DEP_YUKSEK_HAT = True
DEP_HIZLI_GECIS = False
EV_SAVUNMA_EKSIK_ETKISI = 0.05
DEP_SAVUNMA_EKSIK_ETKISI = 0.10

PAGE_TEMPLATE = """
<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Maç Analiz Karar Panosu</title>
  <style>
    * { box-sizing: border-box; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; }
    body { margin: 0; background: #090d16; color: #f8fafc; padding: 12px; }
    .container { max-width: 780px; margin: 0 auto; }
    .form-card { background: #0f172a; border: 1px solid #334155; border-radius: 14px; padding: 16px; margin-bottom: 14px; }
    h1 { margin: 0 0 12px; font-size: 19px; color: #f8fafc; }
    label { display: block; font-size: 12px; color: #94a3b8; margin: 10px 0 4px; font-weight: 600; }
    input[type="text"] {
      width: 100%; padding: 11px 12px; border-radius: 9px;
      border: 1px solid #334155; background: #1e293b; color: #f8fafc; font-size: 14px;
    }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    button.submit-btn {
      width: 100%; margin-top: 14px; padding: 12px; border: none; border-radius: 10px;
      background: #16a34a; color: #ffffff; font-size: 15px; font-weight: 700; cursor: pointer;
    }
    button.submit-btn:active { background: #15803d; }
    .err-card {
      margin: 14px 0; padding: 14px 16px; background: #2a1215;
      border: 1px solid #ef4444; border-radius: 12px; color: #fca5a5; font-size: 13px; line-height: 1.5;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="form-card">
      <h1>Maç Analiz &amp; Karar Panosu</h1>
      <form method="POST" action="/">
        <label>TAKIM_IKILISI (/ veya - ile)</label>
        <input type="text" name="takim_ikilisi" value="{{ form.takim_ikilisi }}" placeholder="Örn: malaga-real sociead" required />

        <div class="grid-2">
          <div>
            <label>LIG_KODU (AUTO veya kod)</label>
            <input type="text" name="lig_kodu" value="{{ form.lig_kodu }}" placeholder="AUTO, PL, PD..." />
          </div>
          <div>
            <label>TARIH (GG.AA.YYYY veya YYYY-AA-GG)</label>
            <input type="text" name="tarih" value="{{ form.tarih }}" placeholder="18.10.2026" />
          </div>
        </div>

        <button class="submit-btn" type="submit">Analiz Et</button>
      </form>
    </div>

    {% if error %}
      <div class="err-card"><strong>Hata:</strong> {{ error }}</div>
    {% endif %}

    {% if pano_html %}
      {{ pano_html | safe }}
      <script>
        setTimeout(function() {
          var el = document.getElementById("sonuc-ust");
          if (el) { el.scrollIntoView({ behavior: "smooth", block: "start" }); }
        }, 120);
      </script>
    {% endif %}
  </div>
</body>
</html>
"""


def _headers(api_key):
    key = (api_key or "").strip()
    if not key:
        raise ValueError("API_KEY boş olamaz.")
    return {"X-Auth-Token": key}


def _api_get(api_key, endpoint, params=None):
    url = f"{BASE_URL}{endpoint}"
    resp = requests.get(url, headers=_headers(api_key), params=params, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code} ({endpoint}): {resp.text[:250]}")
    return resp.json()


def _takim_ikilisi_ayir(ikili_str):
    ham = (ikili_str or "").strip()
    temiz = ham.replace(" - ", "/").replace("-", "/")
    parcalar = [p.strip() for p in temiz.split("/") if p.strip()]
    ev = parcalar[0] if len(parcalar) > 0 else ""
    dep = parcalar[1] if len(parcalar) > 1 else ""
    if not ev or not dep:
        raise ValueError("TAKIM_IKILISI 'Ev Sahibi / Deplasman' veya 'Ev Sahibi - Deplasman' şeklinde girilmelidir.")
    return ev, dep


def _tarih_parse(tarih_str):
    s = (tarih_str or "").strip()
    if not s:
        return datetime.utcnow().date()
    if len(s.split(".")) == 2:
        s = f"{s}.2026"
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Geçersiz tarih: {tarih_str}")


def _mac_tarihi_once_veya_esit_mi(match, referans_tarih):
    if not referans_tarih:
        return True
    utc_date = match.get("utcDate", "")
    if not utc_date:
        return True
    try:
        return datetime.fromisoformat(utc_date.replace("Z", "+00:00")).date() <= referans_tarih
    except ValueError:
        return True


def _normalize_isim(text):
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"\b(fc|cf|sc|afc|cd|ud|rc|rcd|ca|sd|sv|vfb|fsv|ssc|as|ac|us|real|club|de|balompie)\b", " ", t.lower())
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _isim_eslesme_skoru(aday_adi, aranan_adi):
    a_raw = (aday_adi or "").lower().strip()
    b_raw = (aranan_adi or "").lower().strip()
    if not b_raw or not a_raw:
        return 0.0
    if b_raw in a_raw or a_raw in b_raw:
        return 0.92
    a_norm = _normalize_isim(a_raw)
    b_norm = _normalize_isim(b_raw)
    if not b_norm or not a_norm:
        return SequenceMatcher(None, b_raw, a_raw).ratio()
    if b_norm in a_norm or a_norm in b_norm:
        return 0.90
    ratio = SequenceMatcher(None, b_norm, a_norm).ratio()
    b_tokens = set(b_norm.split())
    a_tokens = set(a_norm.split())
    if b_tokens and a_tokens:
        overlap = len(b_tokens & a_tokens) / max(len(b_tokens), len(a_tokens))
        ratio = max(ratio, 0.45 + 0.5 * overlap)
    return ratio


def _mac_ve_lig_bul(api_key, lig_kodu, ev_adi, dep_adi, hedef_tarih):
    kod = (lig_kodu or "").strip().upper()
    d_from = (hedef_tarih - timedelta(days=3)).isoformat()
    d_to = (hedef_tarih + timedelta(days=3)).isoformat()

    if kod and kod != "AUTO":
        data = _api_get(api_key, f"/competitions/{kod}/matches", params={"dateFrom": d_from, "dateTo": d_to})
        aday_maclar = data.get("matches", [])
        lig_adaylari = [(kod, aday_maclar)]
    else:
        lig_adaylari = []
        for code in AUTO_LEAGUES:
            try:
                d = _api_get(api_key, f"/competitions/{code}/matches", params={"dateFrom": d_from, "dateTo": d_to})
                lig_adaylari.append((code, d.get("matches", [])))
            except Exception:
                continue
        if not lig_adaylari:
            d = _api_get(api_key, "/matches", params={"dateFrom": d_from, "dateTo": d_to})
            lig_adaylari.append(("AUTO", d.get("matches", [])))

    en_iyi_cift = None
    en_iyi_tek = None

    for code, m_list in lig_adaylari:
        for m in m_list:
            h_name = m.get("homeTeam", {}).get("name", "")
            a_name = m.get("awayTeam", {}).get("name", "")
            s_h = _isim_eslesme_skoru(h_name, ev_adi)
            s_a = _isim_eslesme_skoru(a_name, dep_adi)
            comp = m.get("competition", {})
            c_code = comp.get("code") or code
            c_id = comp.get("id")

            if s_h >= 0.60 and s_a >= 0.60:
                cift_skor = (s_h + s_a) / 2.0
                if en_iyi_cift is None or cift_skor > en_iyi_cift[0]:
                    en_iyi_cift = (cift_skor, m, c_code, c_id)

            tek_skor = max(s_h, s_a)
            if tek_skor >= 0.65:
                if en_iyi_tek is None or tek_skor > en_iyi_tek[0]:
                    en_iyi_tek = (tek_skor, m, c_code, c_id)

    if en_iyi_cift is not None:
        _, m, c_code, c_id = en_iyi_cift
        return m, c_code, c_id
    if en_iyi_tek is not None:
        _, m, c_code, c_id = en_iyi_tek
        return m, c_code, c_id

    ornekler = []
    for code, m_list in lig_adaylari[:4]:
        for m in m_list[:4]:
            ornekler.append(
                f"{m.get('utcDate', '')[:10]} | {code} | {m.get('homeTeam', {}).get('name', '')} - {m.get('awayTeam', {}).get('name', '')}"
            )
    raise ValueError(f"Maç bulunamadı ({ev_adi} vs {dep_adi}, {d_from}..{d_to}). Örnekler: {ornekler}")


def _takim_mac_sonucu(match, team_id):
    if match.get("status") != "FINISHED":
        return None
    ft = match.get("score", {}).get("fullTime", {})
    hg, ag = ft.get("home"), ft.get("away")
    if None in (hg, ag):
        return None

    h_id = match.get("homeTeam", {}).get("id")
    a_id = match.get("awayTeam", {}).get("id")
    if team_id == h_id:
        gf, ga, opp_id = hg, ag, a_id
    elif team_id == a_id:
        gf, ga, opp_id = ag, hg, h_id
    else:
        return None

    sonuc = "W" if gf > ga else ("D" if gf == ga else "L")
    return {"sonuc": sonuc, "gf": gf, "ga": ga, "opp_id": opp_id}


def _tarihe_gore_tablo_olustur(comp_matches, fallback_table, referans_tarih=None):
    takimlar = {}

    for row in fallback_table or []:
        t_info = row.get("team", {})
        tid = t_info.get("id")
        if tid is not None:
            takimlar[tid] = {
                "team": t_info,
                "playedGames": 0,
                "won": 0,
                "draw": 0,
                "lost": 0,
                "goalsFor": 0,
                "goalsAgainst": 0,
                "goalDifference": 0,
                "points": 0,
            }

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue

        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_id, a_id = h_info.get("id"), a_info.get("id")
        if None in (h_id, a_id):
            continue

        for tid, t_info in ((h_id, h_info), (a_id, a_info)):
            if tid not in takimlar:
                takimlar[tid] = {
                    "team": t_info,
                    "playedGames": 0,
                    "won": 0,
                    "draw": 0,
                    "lost": 0,
                    "goalsFor": 0,
                    "goalsAgainst": 0,
                    "goalDifference": 0,
                    "points": 0,
                }

        h_rec, a_rec = takimlar[h_id], takimlar[a_id]
        h_rec["playedGames"] += 1
        a_rec["playedGames"] += 1
        h_rec["goalsFor"] += hg
        h_rec["goalsAgainst"] += ag
        a_rec["goalsFor"] += ag
        a_rec["goalsAgainst"] += hg

        if hg > ag:
            h_rec["won"] += 1
            h_rec["points"] += 3
            a_rec["lost"] += 1
        elif ag > hg:
            a_rec["won"] += 1
            a_rec["points"] += 3
            h_rec["lost"] += 1
        else:
            h_rec["draw"] += 1
            a_rec["draw"] += 1
            h_rec["points"] += 1
            a_rec["points"] += 1

    if not takimlar:
        return fallback_table or []

    for rec in takimlar.values():
        rec["goalDifference"] = rec["goalsFor"] - rec["goalsAgainst"]

    sirali = sorted(
        takimlar.values(),
        key=lambda r: (
            r["points"],
            r["goalDifference"],
            r["goalsFor"],
            (r.get("team", {}).get("name") or ""),
        ),
        reverse=True,
    )
    for idx, rec in enumerate(sirali, start=1):
        rec["position"] = idx
    return sirali


def _son_n_mac_form(comp_matches, team_id, n_mac=5, referans_tarih=None):
    kayitlar = []
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        utc_date = m.get("utcDate", "")
        res = _takim_mac_sonucu(m, team_id)
        if res:
            kayitlar.append((utc_date, res))
    kayitlar.sort(key=lambda x: x[0])
    son_n = [r for _, r in kayitlar[-max(1, n_mac):]]
    if not son_n:
        return None
    return {
        "say": len(son_n),
        "gf_avg": sum(x["gf"] for x in son_n) / len(son_n),
        "ga_avg": sum(x["ga"] for x in son_n) / len(son_n),
        "form_str": "".join(x["sonuc"] for x in son_n),
    }


def _poisson_pmf(k, lam):
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, form_w):
    h_played = max(1, h_row.get("playedGames", 1))
    a_played = max(1, a_row.get("playedGames", 1))

    s_h_gf = (h_row.get("goalsFor", h_row.get("gf", 0)) or 0) / h_played
    s_h_ga = (h_row.get("goalsAgainst", h_row.get("ga", 0)) or 0) / h_played
    s_a_gf = (a_row.get("goalsFor", a_row.get("gf", 0)) or 0) / a_played
    s_a_ga = (a_row.get("goalsAgainst", a_row.get("ga", 0)) or 0) / a_played

    n_h_gf = h_son_n["gf_avg"] if h_son_n else s_h_gf
    n_h_ga = h_son_n["ga_avg"] if h_son_n else s_h_ga
    n_a_gf = a_son_n["gf_avg"] if a_son_n else s_a_gf
    n_a_ga = a_son_n["ga_avg"] if a_son_n else s_a_ga

    eff_h_gf = s_h_gf * (1.0 - form_w) + n_h_gf * form_w
    eff_h_ga = s_h_ga * (1.0 - form_w) + n_h_ga * form_w
    eff_a_gf = s_a_gf * (1.0 - form_w) + n_a_gf * form_w
    eff_a_ga = s_a_ga * (1.0 - form_w) + n_a_ga * form_w

    lig_ort = max(0.8, ((s_h_gf + s_a_gf) / 2.0) or 1.35)
    lam_h = ((eff_h_gf * eff_a_ga) / lig_ort) * (1.0 + DEP_SAVUNMA_EKSIK_ETKISI)
    lam_a = ((eff_a_gf * eff_h_ga) / lig_ort) * (1.0 + EV_SAVUNMA_EKSIK_ETKISI)

    stil_kayma = 0.0
    if EV_YUKSEK_HAT and DEP_HIZLI_GECIS:
        stil_kayma -= 0.12
    if DEP_YUKSEK_HAT and EV_HIZLI_GECIS:
        stil_kayma += 0.12

    lam_h = max(0.15, lam_h * (1.0 + stil_kayma))
    lam_a = max(0.15, lam_a * (1.0 - stil_kayma))

    p_h = p_d = p_a = 0.0
    for g1 in range(7):
        for g2 in range(7):
            pr = _poisson_pmf(g1, lam_h) * _poisson_pmf(g2, lam_a)
            if g1 > g2:
                p_h += pr
            elif g1 == g2:
                p_d += pr
            else:
                p_a += pr

    top = p_h + p_d + p_a
    return {
        "p_ev": round((p_h / top) * 100, 1),
        "p_ber": round((p_d / top) * 100, 1),
        "p_dep": round((p_a / top) * 100, 1),
        "xg_ev": round(lam_h, 2),
        "xg_dep": round(lam_a, 2),
        "n_h_gf": n_h_gf,
        "n_h_ga": n_h_ga,
        "n_a_gf": n_a_gf,
        "n_a_ga": n_a_ga,
    }


def _son_iki_saha_maci(comp_matches, team_id, saha="ev", referans_tarih=None):
    filtreli = []
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        utc_date = m.get("utcDate", "")
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue

        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_id, a_id = h_info.get("id"), a_info.get("id")
        h_name = h_info.get("shortName") or h_info.get("name", "Ev")
        a_name = a_info.get("shortName") or a_info.get("name", "Dep")

        if saha == "ev" and h_id == team_id:
            filtreli.append((utc_date, f"{h_name} {hg}-{ag} {a_name}"))
        elif saha == "dep" and a_id == team_id:
            filtreli.append((utc_date, f"{h_name} {hg}-{ag} {a_name}"))

    filtreli.sort(key=lambda x: x[0])
    return [metin for _, metin in filtreli[-2:]]


def _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, team_id, opp_team_id, referans_tarih=None):
    m8_1fark = m9_2plus_fark = iy_berabere_say = 0
    t_ortaklar, o_ortaklar = set(), set()

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        r_t = _takim_mac_sonucu(m, team_id)
        if r_t:
            t_ortaklar.add(r_t["opp_id"])
        r_o = _takim_mac_sonucu(m, opp_team_id)
        if r_o:
            o_ortaklar.add(r_o["opp_id"])

    ortak_idler = t_ortaklar & o_ortaklar

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue

        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        h_ft, a_ft = ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue

        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id and a_id in ortak_idler:
            t_ht, o_ht, t_ft, o_ft = h_ht, a_ht, h_ft, a_ft
        elif team_id == a_id and h_id in ortak_idler:
            t_ht, o_ht, t_ft, o_ft = a_ht, h_ht, a_ft, h_ft
        else:
            continue

        if t_ht == o_ht:
            iy_berabere_say += 1
            if t_ft > o_ft:
                fark = t_ft - o_ft
                if fark == 1:
                    m8_1fark += 1
                elif fark >= 2:
                    m9_2plus_fark += 1

    return m8_1fark, m9_2plus_fark, iy_berabere_say


def _sezon_iy_2y_istatistik(comp_matches, team_id, referans_tarih=None):
    toplam = iy_0 = iy_onde = iy_geride = 0
    iy_gf_toplam = iy_ga_toplam = 0

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue

        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        h_ft, a_ft = ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue

        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id:
            t_ht, o_ht = h_ht, a_ht
        elif team_id == a_id:
            t_ht, o_ht = a_ht, h_ht
        else:
            continue

        toplam += 1
        iy_gf_toplam += t_ht
        iy_ga_toplam += o_ht

        if t_ht == o_ht:
            iy_0 += 1
        elif t_ht > o_ht:
            iy_onde += 1
        else:
            iy_geride += 1

    iy_onde_oran = (iy_onde / toplam * 100.0) if toplam > 0 else 0.0
    iy_gf_avg = (iy_gf_toplam / toplam) if toplam > 0 else 0.0

    return {
        "toplam": toplam,
        "iy_0": iy_0,
        "iy_onde": iy_onde,
        "iy_geride": iy_geride,
        "iy_onde_oran": round(iy_onde_oran, 1),
        "iy_gf_avg": round(iy_gf_avg, 2),
    }


def _ortak_rakip_ilk4_analizi(comp_matches, team_id, opp_team_id, referans_tarih=None):
    t_all, o_all = {}, {}
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        r_t = _takim_mac_sonucu(m, team_id)
        if r_t:
            t_all.setdefault(r_t["opp_id"], []).append(r_t)
        r_o = _takim_mac_sonucu(m, opp_team_id)
        if r_o:
            o_all.setdefault(r_o["opp_id"], []).append(r_o)

    ortak_idler = set(t_all.keys()) & set(o_all.keys())

    def ozet(kayit):
        mac_say = w = d = l = gf = ga = puan = 0
        for oid in ortak_idler:
            for item in kayit.get(oid, []):
                mac_say += 1
                gf += item["gf"]
                ga += item["ga"]
                if item["sonuc"] == "W":
                    w += 1
                    puan += 3
                elif item["sonuc"] == "D":
                    d += 1
                    puan += 2
                else:
                    l += 1
        return {
            "mac_say": mac_say,
            "w": w,
            "d": d,
            "l": l,
            "gf": gf,
            "ga": ga,
            "ort_gf": (gf / mac_say) if mac_say > 0 else 0.0,
            "ort_ga": (ga / mac_say) if mac_say > 0 else 0.0,
            "puan": puan,
        }

    return len(ortak_idler), ozet(t_all), ozet(o_all)


def _uc_adimli_karar_motoru(
    a_label, b_label,
    h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg,
    h_m5, a_m5, h_m8, h_m9, a_m8, a_m9,
    h_iy_stat, a_iy_stat
):
    m3_ga_fark = abs(h_ga_avg - a_ga_avg)
    m3_gf_fark = abs(h_gf_avg - a_gf_avg)
    beraberlik_adayi_020 = m3_ga_fark <= 0.20

    if beraberlik_adayi_020:
        adim1_baslik = "BERABERLİK ADAYI (0.20 Fark Kuralı Aktif)"
        adim1_detay = f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {m3_ga_fark:.2f} (<= 0.20)"
        adim1_renk = "#f59e0b"
        adim1_bg = "rgba(245, 158, 11, 0.14)"
    else:
        adim1_baslik = "TARAF MAÇI / YENEN-YENİLEN ADAYI (0.20 Fark Aşıldı)"
        adim1_detay = f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {m3_ga_fark:.2f} (> 0.20)"
        adim1_renk = "#38bdf8"
        adim1_bg = "rgba(56, 189, 248, 0.14)"

    m5_ustun = "A" if h_m5 > a_m5 else ("B" if a_m5 > h_m5 else "ESIT")
    m3_skor_a = (1 if h_gf_avg > a_gf_avg else 0) + (1 if h_ga_avg < a_ga_avg else 0)
    m3_skor_b = (1 if a_gf_avg > h_gf_avg else 0) + (1 if a_ga_avg < h_ga_avg else 0)
    m3_ustun = "A" if m3_skor_a > m3_skor_b else ("B" if m3_skor_b > m3_skor_a else "ESIT")

    if m5_ustun == "A" and m3_ustun == "A":
        adim2_baslik = f"AĞIR BASAN: {a_label} (Tam Uyum: M5 + M3)"
        adim2_renk = "#34d399"
    elif m5_ustun == "B" and m3_ustun == "B":
        adim2_baslik = f"AĞIR BASAN: {b_label} (Tam Uyum: M5 + M3)"
        adim2_renk = "#34d399"
    elif m5_ustun in ("A", "B"):
        secilen_etiket = a_label if m5_ustun == "A" else b_label
        adim2_baslik = f"ÖNE ÇIKAN: {secilen_etiket} (M5 Önde | M3 Direnç/0.20 Kontrol)"
        adim2_renk = "#fbbf24"
    elif m3_ustun in ("A", "B"):
        secilen_etiket = a_label if m3_ustun == "A" else b_label
        adim2_baslik = f"ÖNE ÇIKAN: {secilen_etiket} (M5 Eşit | M3 Üstün)"
        adim2_renk = "#fbbf24"
    else:
        adim2_baslik = "TAM DENGE (M5 ve M3 Eşit)"
        adim2_renk = "#94a3b8"

    adim2_detay = (
        f"M5 Ortak Rakip: {a_label} (+{h_m5}) vs {b_label} (+{a_m5}) | "
        f"M3 Atılan: {h_gf_avg:.2f} vs {a_gf_avg:.2f} (Fark: {m3_gf_fark:.2f})"
    )

    h_iy_oran = h_iy_stat["iy_onde_oran"]
    a_iy_oran = a_iy_stat["iy_onde_oran"]
    h_iy1_35 = h_iy_oran >= 35.0
    a_iy1_35 = a_iy_oran >= 35.0

    h_iy_gf_avg = h_iy_stat["iy_gf_avg"]
    a_iy_gf_avg = a_iy_stat["iy_gf_avg"]
    iy_gol_ort_fark = abs(h_iy_gf_avg - a_iy_gf_avg)

    destek_a = (1 if h_m5 > a_m5 else 0) + m3_skor_a + (1 if (h_m8 + h_m9) > (a_m8 + a_m9) else 0)
    destek_b = (1 if a_m5 > h_m5 else 0) + m3_skor_b + (1 if (a_m8 + a_m9) > (h_m8 + h_m9) else 0)
    ikinci_yari_hak_eden = a_label if destek_a >= destek_b else b_label
    guclu_uyum = abs(destek_a - destek_b) >= 2

    if h_iy1_35 and a_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: Gol Dengesiz (Fark: {iy_gol_ort_fark:.2f}) | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#f59e0b"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: Gol Dengesiz (Fark: {iy_gol_ort_fark:.2f}) | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#fbbf24"
    elif h_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {a_label} | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "ÇOK GÜÇLÜ" if (m5_ustun == "A" or m3_ustun == "A") else "GÜÇLÜ"
            adim3_renk = "#34d399" if sinyal_seviyesi == "ÇOK GÜÇLÜ" else "#38bdf8"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {a_label} | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if (m5_ustun == "A" or m3_ustun == "A") else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"
    elif a_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {b_label} | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "ÇOK GÜÇLÜ" if (m5_ustun == "B" or m3_ustun == "B") else "GÜÇLÜ"
            adim3_renk = "#34d399" if sinyal_seviyesi == "ÇOK GÜÇLÜ" else "#38bdf8"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {b_label} | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if (m5_ustun == "B" or m3_ustun == "B") else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"
    else:
        if beraberlik_adayi_020:
            kisa_tahmin = "(Tahmini) İlk Yarı: 0 | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#f59e0b"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: 0 | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"

    sinyal_etiketi = f"SİNYAL: {sinyal_seviyesi}"
    adim3_detay = (
        f"İY Galibiyet (>=%35): {a_label} %{h_iy_oran} ({h_iy_stat['iy_onde']}/{h_iy_stat['toplam']}) | "
        f"{b_label} %{a_iy_oran} ({a_iy_stat['iy_onde']}/{a_iy_stat['toplam']}) • "
        f"İY Gol Ort: {a_label} {h_iy_gf_avg:.2f} vs {b_label} {a_iy_gf_avg:.2f} (Fark: {iy_gol_ort_fark:.2f}) • "
        f"0.20 Fark: {m3_ga_fark:.2f} ({'Aktif' if beraberlik_adayi_020 else 'Pasif'})"
    )

    return {
        "adim1_baslik": adim1_baslik,
        "adim1_detay": adim1_detay,
        "adim1_renk": adim1_renk,
        "adim1_bg": adim1_bg,
        "adim2_baslik": adim2_baslik,
        "adim2_detay": adim2_detay,
        "adim2_renk": adim2_renk,
        "adim3_baslik": f"{kisa_tahmin}  [{sinyal_etiketi}]",
        "adim3_detay": adim3_detay,
        "adim3_renk": adim3_renk,
        "kisa_tahmin": kisa_tahmin,
        "sinyal_etiketi": sinyal_etiketi,
    }


def _satir_renklendir_html(satir):
    esc = html.escape(satir)
    renk = "#e2e8f0"
    bg = "rgba(30, 41, 59, 0.55)"
    sol_serit = "#475569"

    if satir.startswith("M1:"):
        renk, sol_serit = "#93c5fd", "#3b82f6"
    elif satir.startswith("M2:"):
        renk, sol_serit = "#c4b5fd", "#8b5cf6"
    elif satir.startswith("M3:"):
        renk, sol_serit, bg = "#fde68a", "#f59e0b", "rgba(245, 158, 11, 0.10)"
    elif satir.startswith("M4"):
        renk, sol_serit = "#67e8f9", "#06b6d4"
    elif satir.startswith("M5"):
        renk, sol_serit, bg = "#6ee7b7", "#10b981", "rgba(16, 185, 129, 0.10)"
    elif satir.startswith("M6:"):
        renk, sol_serit = "#f9a8d4", "#ec4899"
    elif satir.startswith("M7:"):
        renk, sol_serit = "#fdba74", "#f97316"
    elif satir.startswith("M8") or satir.startswith("M9"):
        renk, sol_serit, bg = "#fca5a5", "#ef4444", "rgba(239, 68, 68, 0.09)"

    return (
        f'<div style="padding: 8px 12px; margin-bottom: 7px; border-radius: 6px; '
        f'background: {bg}; border-left: 3px solid {sol_serit}; color: {renk}; '
        f'font-size: 13px; line-height: 1.5; letter-spacing: 0.2px;">{esc}</div>'
    )


def _tam_pano_html_olustur(ev_girisi, dep_girisi, hedef_tarih, tespit_lig, mac, comp_matches, table):
    hafta_no = mac.get("matchday", 0)
    home_info, away_info = mac.get("homeTeam", {}), mac.get("awayTeam", {})
    home_id, away_id = home_info.get("id"), away_info.get("id")
    home_name, away_name = home_info.get("name", ev_girisi), away_info.get("name", dep_girisi)

    a_label, b_label = f"A: {home_name}", f"B: {away_name}"

    pos_map = {r.get("team", {}).get("id"): r.get("position") for r in table}
    row_map = {r.get("team", {}).get("id"): r for r in table}

    h_row, a_row = row_map.get(home_id, {}), row_map.get(away_id, {})
    h_pos, a_pos = pos_map.get(home_id, 99), pos_map.get(away_id, 99)

    h_played, a_played = max(1, h_row.get("playedGames", 1)), max(1, a_row.get("playedGames", 1))
    h_won, a_won = h_row.get("won", 0), a_row.get("won", 0)
    h_draw, a_draw = h_row.get("draw", 0), a_row.get("draw", 0)
    h_gf, a_gf = h_row.get("goalsFor", h_row.get("gf", 0)), a_row.get("goalsFor", a_row.get("gf", 0))
    h_ga, a_ga = h_row.get("goalsAgainst", h_row.get("ga", 0)), a_row.get("goalsAgainst", a_row.get("ga", 0))

    h_gf_avg, a_gf_avg = h_gf / h_played, a_gf / a_played
    h_ga_avg, a_ga_avg = h_ga / h_played, a_ga / a_played

    puan_ev = puan_ber = puan_dep = 100.0
    detaylar = []

    puan_ev += 1.0
    detaylar.append(f"M1: Saha avantaji -> {a_label} (+1)")
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            puan_ev += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            puan_dep += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")

    if h_draw > a_draw:
        puan_ev += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({h_draw} vs {a_draw}) -> {a_label} (+1)")
    elif a_draw > h_draw:
        puan_dep += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({a_draw} vs {h_draw}) -> {b_label} (+1)")

    if h_gf_avg > a_gf_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Mac basi atilan gol ({h_gf_avg:.2f} vs {a_gf_avg:.2f}) -> {a_label} (+1)")
    elif a_gf_avg > h_gf_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Mac basi atilan gol ({a_gf_avg:.2f} vs {h_gf_avg:.2f}) -> {b_label} (+1)")

    if h_ga_avg < a_ga_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Mac basi yenilen gol ({h_ga_avg:.2f} vs {a_ga_avg:.2f}) -> {a_label} (+1)")
    elif a_ga_avg < h_ga_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Mac basi yenilen gol ({a_ga_avg:.2f} vs {h_ga_avg:.2f}) -> {b_label} (+1)")

    if abs(h_played - a_played) <= 1 and abs(h_ga - a_ga) >= 4:
        if h_ga < a_ga:
            detaylar.append(f"M4: {a_label} Defans iyi ({h_ga} vs {a_ga}) | {b_label} Defans kotu")
        else:
            detaylar.append(f"M4: {b_label} Defans iyi ({a_ga} vs {h_ga}) | {a_label} Defans kotu")

    def ortak_rakip_puani(tid, oid_rakip, referans_tarih=None):
        t_map, o_map = {}, {}
        for m in comp_matches:
            if m.get("status") != "FINISHED":
                continue
            if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
                continue
            r_t = _takim_mac_sonucu(m, tid)
            if r_t:
                t_map.setdefault(r_t["opp_id"], []).append(r_t["sonuc"])
            r_o = _takim_mac_sonucu(m, oid_rakip)
            if r_o:
                o_map.setdefault(r_o["opp_id"], []).append(r_o["sonuc"])
        ortak_idler = set(t_map.keys()) & set(o_map.keys())
        top_puan = 0
        for oid in ortak_idler:
            for s in t_map[oid]:
                if s == "W":
                    top_puan += 3
                elif s == "D":
                    top_puan += 2
        return top_puan, len(ortak_idler)

    h_m5, h_ortak_say = ortak_rakip_puani(home_id, away_id, hedef_tarih)
    a_m5, a_ortak_say = ortak_rakip_puani(away_id, home_id, hedef_tarih)
    puan_ev += h_m5
    puan_dep += a_m5
    detaylar.append(f"M5 ({a_label}): {h_ortak_say} ortak rakip -> (+{h_m5})")
    detaylar.append(f"M5 ({b_label}): {a_ortak_say} ortak rakip -> (+{a_m5})")

    if abs(h_won - a_won) > 2 and abs(h_draw - a_draw) > 2:
        if h_won > a_won and h_draw > a_draw:
            puan_ev += 2.0
            detaylar.append(f"M6: G ve B farki > 2 -> {a_label} (+2)")
        elif a_won > h_won and a_draw > h_draw:
            puan_dep += 2.0
            detaylar.append(f"M6: G ve B farki > 2 -> {b_label} (+2)")

    for tid, t_etiket, tpos, tdraw, tga_avg, is_home in [
        (home_id, a_label, h_pos, h_draw, h_ga_avg, True),
        (away_id, b_label, a_pos, a_draw, a_ga_avg, False),
    ]:
        ust_takimlar = [r for r in table if r.get("position", 99) < tpos]
        uygun_say = sum(
            1 for ur in ust_takimlar
            if tdraw > ur.get("draw", 0) and tga_avg < (ur.get("goalsAgainst", ur.get("ga", 0)) / max(1, ur.get("playedGames", 1)))
        )
        if uygun_say >= 2:
            if is_home:
                puan_ev += 1.0
            else:
                puan_dep += 1.0
            detaylar.append(f"M7: Ustteki {uygun_say} takima gore fazla B ve az yenilen gol -> {t_etiket} (+1)")

    h_m8, h_m9, h_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, home_id, away_id, hedef_tarih)
    a_m8, a_m9, a_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, away_id, home_id, hedef_tarih)
    h_ek_puan, a_ek_puan = h_m8 + h_m9, a_m8 + a_m9
    puan_ev += h_ek_puan
    puan_dep += a_ek_puan

    detaylar.append(f"M8 ({a_label}): {h_iy_b} IY beraberliginden 1 farkla galibiyet -> (+{h_m8})")
    detaylar.append(f"M9 ({a_label}): {h_iy_b} IY beraberliginden 2+ farkla galibiyet -> (+{h_m9})")
    detaylar.append(f"M8 ({b_label}): {a_iy_b} IY beraberliginden 1 farkla galibiyet -> (+{a_m8})")
    detaylar.append(f"M9 ({b_label}): {a_iy_b} IY beraberliginden 2+ farkla galibiyet -> (+{a_m9})")

    h_son_n = _son_n_mac_form(comp_matches, home_id, SON_N_MAC, hedef_tarih)
    a_son_n = _son_n_mac_form(comp_matches, away_id, SON_N_MAC, hedef_tarih)
    prob = _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, FORM_AGIRLIGI)

    h_iy_stat = _sezon_iy_2y_istatistik(comp_matches, home_id, hedef_tarih)
    a_iy_stat = _sezon_iy_2y_istatistik(comp_matches, away_id, hedef_tarih)

    karar = _uc_adimli_karar_motoru(
        a_label, b_label,
        h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg,
        h_m5, a_m5, h_m8, h_m9, a_m8, a_m9,
        h_iy_stat, a_iy_stat
    )

    a_son2_ev = _son_iki_saha_maci(comp_matches, home_id, saha="ev", referans_tarih=hedef_tarih)
    a_son2_dep = _son_iki_saha_maci(comp_matches, home_id, saha="dep", referans_tarih=hedef_tarih)
    b_son2_ev = _son_iki_saha_maci(comp_matches, away_id, saha="ev", referans_tarih=hedef_tarih)
    b_son2_dep = _son_iki_saha_maci(comp_matches, away_id, saha="dep", referans_tarih=hedef_tarih)

    def liste_html(items):
        if not items:
            return '<div style="color:#64748b; font-size:12px; padding:4px 0;">Kayıtlı maç yok</div>'
        return "".join(
            f'<div style="font-size:13px; color:#e2e8f0; padding:4px 0;">• {html.escape(x)}</div>'
            for x in items
        )

    detay_satirlari_html = "".join(_satir_renklendir_html(d) for d in detaylar)

    # 2. Bölüm — Ortak Rakip Derin Analizi
    puan_ev_2 = puan_ber_2 = puan_dep_2 = 100.0
    detaylar_2 = []

    puan_ev_2 += 1.0
    detaylar_2.append(f"M1: Saha avantaji -> {a_label} (+1)")
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            puan_ev_2 += 1.0
            detaylar_2.append(f"M1: Sira farki > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            puan_dep_2 += 1.0
            detaylar_2.append(f"M1: Sira farki > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")

    if h_draw > a_draw:
        puan_ev_2 += 1.0
        detaylar_2.append(f"M2: Beraberlik fazla ({h_draw} vs {a_draw}) -> {a_label} (+1)")
    elif a_draw > h_draw:
        puan_dep_2 += 1.0
        detaylar_2.append(f"M2: Beraberlik fazla ({a_draw} vs {h_draw}) -> {b_label} (+1)")

    if h_gf_avg > a_gf_avg:
        puan_ev_2 += 1.0
        detaylar_2.append(f"M3: Mac basi atilan gol ort ({h_gf_avg:.2f} vs {a_gf_avg:.2f}) -> {a_label} (+1)")
    elif a_gf_avg > h_gf_avg:
        puan_dep_2 += 1.0
        detaylar_2.append(f"M3: Mac basi atilan gol ort ({a_gf_avg:.2f} vs {h_gf_avg:.2f}) -> {b_label} (+1)")

    if h_ga_avg < a_ga_avg:
        puan_ev_2 += 1.0
        detaylar_2.append(f"M3: Mac basi yenilen gol ort azligi ({h_ga_avg:.2f} vs {a_ga_avg:.2f}) -> {a_label} (+1)")
    elif a_ga_avg < h_ga_avg:
        puan_dep_2 += 1.0
        detaylar_2.append(f"M3: Mac basi yenilen gol ort azligi ({a_ga_avg:.2f} vs {h_ga_avg:.2f}) -> {b_label} (+1)")

    if abs(h_ga - a_ga) >= 4:
        if h_ga < a_ga:
            detaylar_2.append(f"M4 (Defans): {a_label} Defans iyi ({h_ga} vs {a_ga}) | {b_label} Defans kotu")
        else:
            detaylar_2.append(f"M4 (Defans): {b_label} Defans iyi ({a_ga} vs {h_ga}) | {a_label} Defans kotu")

    ortak_say, h_ort, a_ort = _ortak_rakip_ilk4_analizi(comp_matches, home_id, away_id, hedef_tarih)
    detaylar_2.append(f"M5 (Ortak Rakip): {ortak_say} rakip | {a_label}: {h_ort['mac_say']} mac ({h_ort['puan']}p) | {b_label}: {a_ort['mac_say']} mac ({a_ort['puan']}p)")

    if abs(h_ort["puan"] - a_ort["puan"]) > 5:
        if h_ort["puan"] > a_ort["puan"]:
            puan_ev_2 += 1.0
            detaylar_2.append(f"M5->1: Ortak rakip puan farki > 5 ({h_ort['puan']} vs {a_ort['puan']}) -> {a_label} (+1)")
        else:
            puan_dep_2 += 1.0
            detaylar_2.append(f"M5->1: Ortak rakip puan farki > 5 ({a_ort['puan']} vs {h_ort['puan']}) -> {b_label} (+1)")

    if h_ort["d"] > a_ort["d"]:
        puan_ev_2 += 1.0
        detaylar_2.append(f"M5->2: Ortak rakipte beraberlik fazla ({h_ort['d']} vs {a_ort['d']}) -> {a_label} (+1)")
    elif a_ort["d"] > h_ort["d"]:
        puan_dep_2 += 1.0
        detaylar_2.append(f"M5->2: Ortak rakipte beraberlik fazla ({a_ort['d']} vs {h_ort['d']}) -> {b_label} (+1)")

    if h_ort["mac_say"] > 0 and a_ort["mac_say"] > 0:
        if h_ort["ort_gf"] > a_ort["ort_gf"]:
            puan_ev_2 += 1.0
            detaylar_2.append(f"M5->3: Ortak rakip atilan gol ort ({h_ort['ort_gf']:.2f} vs {a_ort['ort_gf']:.2f}) -> {a_label} (+1)")
        elif a_ort["ort_gf"] > h_ort["ort_gf"]:
            puan_dep_2 += 1.0
            detaylar_2.append(f"M5->3: Ortak rakip atilan gol ort ({a_ort['ort_gf']:.2f} vs {h_ort['ort_gf']:.2f}) -> {b_label} (+1)")

        if h_ort["ort_ga"] < a_ort["ort_ga"]:
            puan_ev_2 += 1.0
            detaylar_2.append(f"M5->3: Ortak rakip yenilen gol ort ({h_ort['ort_ga']:.2f} vs {a_ort['ort_ga']:.2f}) -> {a_label} (+1)")
        elif a_ort["ort_ga"] < h_ort["ort_ga"]:
            puan_dep_2 += 1.0
            detaylar_2.append(f"M5->3: Ortak rakip yenilen gol ort ({a_ort['ort_ga']:.2f} vs {h_ort['ort_ga']:.2f}) -> {b_label} (+1)")

    if abs(h_ort["mac_say"] - a_ort["mac_say"]) <= 1 and abs(h_ort["ga"] - a_ort["ga"]) >= 4:
        if h_ort["ga"] < a_ort["ga"]:
            detaylar_2.append(f"M5->4 (Defans): {a_label} Defans iyi ({h_ort['ga']} vs {a_ort['ga']}) | {b_label} Defans kotu")
        else:
            detaylar_2.append(f"M5->4 (Defans): {b_label} Defans iyi ({a_ort['ga']} vs {h_ort['ga']}) | {a_label} Defans kotu")

    satirlar_2_html = "".join(_satir_renklendir_html(d) for d in detaylar_2)

    return f"""
    <div id="sonuc-ust" style="margin: 14px 0; padding: 18px; background: #0f172a; color: #f8fafc; border: 1px solid #334155; border-radius: 14px; font-family: 'Segoe UI', system-ui, sans-serif; line-height: 1.65;">

      <!-- KÜME 1: MAÇ BAŞLIĞI, PUANLAR, İY/2Y TAHMİNİ VE OLASILIK ÖZETİ -->
      <div style="padding: 16px; background: #1e293b; border-radius: 10px; border: 1px solid #334155; margin-bottom: 18px;">
        <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-bottom: 12px; border-bottom: 1px solid #334155; padding-bottom: 10px;">
          <span style="font-size: 15px; font-weight: 700; color: #f8fafc;">{html.escape(a_label)}  <span style="color:#64748b;">vs</span>  {html.escape(b_label)}</span>
          <span style="font-size: 12px; color: #94a3b8; background:#0f172a; padding: 4px 10px; border-radius: 6px;">Lig: {html.escape(str(tespit_lig))} | Hafta: {hafta_no} | Tarih: {hedef_tarih.strftime('%d.%m.%Y')}</span>
        </div>

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 12px;">
          <div style="padding: 10px 12px; background:#0f172a; border-radius:8px; border-left: 3px solid #60a5fa;">
            <div style="font-size:11px; color:#94a3b8;">EV SAHİBİ PUAN</div>
            <div style="font-size:17px; font-weight:700; color:#60a5fa;">{puan_ev:.1f}</div>
          </div>
          <div style="padding: 10px 12px; background:#0f172a; border-radius:8px; border-left: 3px solid #fbbf24;">
            <div style="font-size:11px; color:#94a3b8;">BERABERLİK BAZ</div>
            <div style="font-size:17px; font-weight:700; color:#fbbf24;">{puan_ber:.1f}</div>
          </div>
          <div style="padding: 10px 12px; background:#0f172a; border-radius:8px; border-left: 3px solid #34d399;">
            <div style="font-size:11px; color:#94a3b8;">DEPLASMAN PUAN</div>
            <div style="font-size:17px; font-weight:700; color:#34d399;">{puan_dep:.1f}</div>
          </div>
        </div>

        <div style="font-size: 13px; color: #f8fafc; margin-bottom: 12px; padding: 10px 12px; background: #0f172a; border-left: 4px solid {karar['adim3_renk']}; border-radius: 8px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
          <div>
            <span style="font-size:11px; color:#94a3b8; display:block;">İY / 2Y TAHMİNİ</span>
            <strong>{html.escape(karar['kisa_tahmin'])}</strong>
          </div>
          <span style="font-size:12px; font-weight:700; color:{karar['adim3_renk']}; background: rgba(30, 41, 59, 0.9); padding: 4px 10px; border-radius: 6px;">{html.escape(karar['sinyal_etiketi'])}</span>
        </div>

        <div style="font-size: 13px; color: #cbd5e1; padding-top: 4px;">
          <strong style="color:#38bdf8;">Olasılık (Poisson):</strong> {html.escape(a_label)} <strong>%{prob['p_ev']}</strong> &nbsp;|&nbsp; Beraberlik <strong>%{prob['p_ber']}</strong> &nbsp;|&nbsp; {html.escape(b_label)} <strong>%{prob['p_dep']}</strong>
          &nbsp;&nbsp;•&nbsp;&nbsp; <strong style="color:#f472b6;">Beklenen Gol (xG):</strong> {prob['xg_ev']} - {prob['xg_dep']}
        </div>
      </div>

      <!-- KÜME 2: 3 ADIMLI KARAR PANOSU -->
      <div style="padding: 16px; background: #1e293b; border-radius: 10px; border: 1px solid #475569; margin-bottom: 18px;">
        <div style="font-size: 14px; font-weight: 700; color: #f8fafc; letter-spacing: 0.4px; margin-bottom: 12px; text-transform: uppercase;">
          3 Adımlı Karar Özeti
        </div>

        <div style="padding: 12px 14px; background: {karar['adim1_bg']}; border-left: 4px solid {karar['adim1_renk']}; border-radius: 8px; margin-bottom: 10px;">
          <div style="font-size: 11px; font-weight: 700; color: {karar['adim1_renk']}; letter-spacing: 0.5px;">1. ADIM — 0.20 FARK KURALI &amp; BERABERLİK FİLTRESİ</div>
          <div style="font-size: 14px; font-weight: 700; color: #f8fafc; margin: 3px 0;">{html.escape(karar['adim1_baslik'])}</div>
          <div style="font-size: 12px; color: #cbd5e1;">{html.escape(karar['adim1_detay'])}</div>
        </div>

        <div style="padding: 12px 14px; background: rgba(15, 23, 42, 0.75); border-left: 4px solid {karar['adim2_renk']}; border-radius: 8px; margin-bottom: 10px;">
          <div style="font-size: 11px; font-weight: 700; color: {karar['adim2_renk']}; letter-spacing: 0.5px;">2. ADIM — YENEN / YENİLEN (M5 + M3 TAÇLANDIRMA)</div>
          <div style="font-size: 14px; font-weight: 700; color: #f8fafc; margin: 3px 0;">{html.escape(karar['adim2_baslik'])}</div>
          <div style="font-size: 12px; color: #cbd5e1;">{html.escape(karar['adim2_detay'])}</div>
        </div>

        <div style="padding: 12px 14px; background: rgba(15, 23, 42, 0.75); border-left: 4px solid {karar['adim3_renk']}; border-radius: 8px;">
          <div style="font-size: 11px; font-weight: 700; color: {karar['adim3_renk']}; letter-spacing: 0.5px;">3. ADIM — %35 İY GALİBİYET / DENGESİZLİK &amp; 0.20 İKİNCİ YARI KURAL</div>
          <div style="font-size: 14px; font-weight: 700; color: #f8fafc; margin: 3px 0;">{html.escape(karar['adim3_baslik'])}</div>
          <div style="font-size: 12px; color: #cbd5e1;">{html.escape(karar['adim3_detay'])}</div>
        </div>
      </div>

      <!-- KÜME 3: M1 - M9 DETAY SATIRLARI -->
      <div style="padding: 16px; background: #1e293b; border-radius: 10px; border: 1px solid #334155; margin-bottom: 18px;">
        <div style="font-size: 14px; font-weight: 700; color: #f8fafc; margin-bottom: 12px;">M1 – M9 Kriter Dökümü</div>
        {detay_satirlari_html}
        <div style="margin-top: 12px; padding-top: 10px; border-top: 1px solid #334155; font-size: 13px; color: #cbd5e1; line-height: 1.8;">
          <div>{html.escape(a_label)} İY beraberlik {h_iy_b} (<span style="color:#f87171; font-weight:700;">{h_m8}</span>):(<span style="color:#34d399; font-weight:700;">{h_m9}</span>) = <strong>{h_ek_puan} puan</strong></div>
          <div>{html.escape(b_label)} İY beraberlik {a_iy_b} (<span style="color:#f87171; font-weight:700;">{a_m8}</span>):(<span style="color:#34d399; font-weight:700;">{a_m9}</span>) = <strong>{a_ek_puan} puan</strong></div>
        </div>
      </div>

      <!-- KÜME 4: İÇ SAHA / DEPLASMAN SON 2 MAÇ -->
      <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 18px;">
        <div style="padding: 14px 16px; background: #1e293b; border-radius: 10px; border-top: 3px solid #60a5fa;">
          <div style="font-weight:700; color:#60a5fa; margin-bottom: 8px;">{html.escape(a_label)}</div>
          <div style="font-size:12px; color:#94a3b8; margin-top: 4px;">Kendi Sahası Son 2 Maç:</div>
          {liste_html(a_son2_ev)}
          <div style="font-size:12px; color:#94a3b8; margin-top: 10px;">Deplasman Son 2 Maç:</div>
          {liste_html(a_son2_dep)}
        </div>

        <div style="padding: 14px 16px; background: #1e293b; border-radius: 10px; border-top: 3px solid #34d399;">
          <div style="font-weight:700; color:#34d399; margin-bottom: 8px;">{html.escape(b_label)}</div>
          <div style="font-size:12px; color:#94a3b8; margin-top: 4px;">Kendi Sahası Son 2 Maç:</div>
          {liste_html(b_son2_ev)}
          <div style="font-size:12px; color:#94a3b8; margin-top: 10px;">Deplasman Son 2 Maç:</div>
          {liste_html(b_son2_dep)}
        </div>
      </div>

      <!-- KÜME 5: 2. BÖLÜM — ORTAK RAKİP DERİN ANALİZİ -->
      <div style="padding: 16px; background: #1e293b; border-radius: 10px; border: 1px solid #334155;">
        <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-bottom: 12px; border-bottom: 1px solid #334155; padding-bottom: 10px;">
          <span style="font-size: 14px; font-weight: 700; color: #38bdf8;">2. BÖLÜM — ORTAK RAKİP DERİN ANALİZİ</span>
          <span style="font-size: 12px; color: #94a3b8;">Ev: <strong style="color:#60a5fa;">{puan_ev_2:.1f}</strong> &nbsp;|&nbsp; Ber: <strong style="color:#fbbf24;">{puan_ber_2:.1f}</strong> &nbsp;|&nbsp; Dep: <strong style="color:#34d399;">{puan_dep_2:.1f}</strong></span>
        </div>
        {satirlar_2_html}
      </div>

    </div>
    """


@app.route("/", methods=["GET", "POST"])
def index():
    form = {
        "takim_ikilisi": "malaga-real sociead",
        "lig_kodu": "AUTO",
        "tarih": "18.10.2026",
    }
    pano_html = None
    error = None

    if request.method == "POST":
        form["takim_ikilisi"] = (request.form.get("takim_ikilisi") or "").strip()
        form["lig_kodu"] = (request.form.get("lig_kodu") or "AUTO").strip().upper()
        form["tarih"] = (request.form.get("tarih") or "18.10.2026").strip()

        try:
            ev_girisi, dep_girisi = _takim_ikilisi_ayir(form["takim_ikilisi"])
            hedef_tarih = _tarih_parse(form["tarih"])
            mac, tespit_lig, _ = _mac_ve_lig_bul(API_KEY, form["lig_kodu"], ev_girisi, dep_girisi, hedef_tarih)
            standings_data = _api_get(API_KEY, f"/competitions/{tespit_lig}/standings")
            raw_table = next((st.get("table", []) for st in standings_data.get("standings", []) if st.get("type") == "TOTAL"), [])
            comp_matches = _api_get(API_KEY, f"/competitions/{tespit_lig}/matches").get("matches", [])
            table = _tarihe_gore_tablo_olustur(comp_matches, raw_table, hedef_tarih)
            pano_html = _tam_pano_html_olustur(ev_girisi, dep_girisi, hedef_tarih, tespit_lig, mac, comp_matches, table)
        except Exception as e:
            error = f"{type(e).__name__} -> {e}"

    return render_template_string(PAGE_TEMPLATE, form=form, pano_html=pano_html, error=error)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
