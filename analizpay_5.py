from datetime import datetime, timedelta, timezone
import math
import os
from typing import Dict, List, Optional, Tuple
from flask import Flask, jsonify, render_template_string, request
import requests

app = Flask(__name__)

# --- VARSAYILAN KULLANICI GİRDİLERİ ---
DEFAULT_API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "6b0a71bd98f343359c26266972effd19")
DEFAULT_LIG_KODU = "AUTO"
DEFAULT_TAKIM_IKILISI = "Liverpool / Tottenham"
DEFAULT_TARIH = "19.12.2026"
DEFAULT_HAFTA = 0
DEFAULT_SON_N_MAC = 5
DEFAULT_FORM_AGIRLIGI = 0.6
DEFAULT_EV_YUKSEK_HAT = False
DEFAULT_EV_HIZLI_GECIS = True
DEFAULT_DEP_YUKSEK_HAT = True
DEFAULT_DEP_HIZLI_GECIS = False
DEFAULT_EV_SAVUNMA_EKSIK = 0.05
DEFAULT_DEP_SAVUNMA_EKSIK = 0.10

BASE_URL = "https://api.football-data.org/v4"
TR_TZ = timezone(timedelta(hours=3))

LIG_SECENEKLERI = [
    ("Otomatik (AUTO)", "AUTO"),
    ("İngiltere Premier Ligi (PL)", "PL"),
    ("İtalya Serie A (SA)", "SA"),
    ("İspanya La Liga (PD)", "PD"),
    ("Almanya Bundesliga (BL1)", "BL1"),
    ("Fransa Ligue 1 (FL1)", "FL1"),
    ("Hollanda Eredivisie (DED)", "DED"),
    ("Portekiz Liga (PPL)", "PPL"),
    ("İngiltere Championship (ELC)", "ELC"),
    ("UEFA Şampiyonlar Ligi (CL)", "CL"),
]
FREE_CODES = ["PL", "SA", "PD", "BL1", "FL1", "DED", "PPL", "ELC", "CL"]

SHARED_SESSION = requests.Session()
_API_CACHE: Dict[Tuple[str, str, Tuple[Tuple[str, str], ...]], Tuple[float, dict]] = {}
CACHE_TTL_SECONDS = 900.0


def _headers(api_key: str) -> Dict[str, str]:
    key = (api_key or "").strip() or DEFAULT_API_KEY.strip()
    if not key:
        raise ValueError("API_KEY boş olamaz.")
    return {"X-Auth-Token": key}


def _api_get(api_key: str, endpoint: str, params: Optional[dict] = None, force_refresh: bool = False) -> dict:
    key = (api_key or "").strip() or DEFAULT_API_KEY.strip()
    params_tuple = tuple(sorted((k, str(v)) for k, v in (params or {}).items()))
    cache_key = (key[-6:], endpoint, params_tuple)
    now = datetime.now(timezone.utc).timestamp()
    if not force_refresh and cache_key in _API_CACHE:
        ts, data = _API_CACHE[cache_key]
        if now - ts < CACHE_TTL_SECONDS:
            return data
    resp = SHARED_SESSION.get(f"{BASE_URL}{endpoint}", headers=_headers(key), params=params, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code} ({endpoint}): {resp.text[:250]}")
    data = resp.json()
    _API_CACHE[cache_key] = (now, data)
    return data


def _takim_ikilisi_ayir(ikili_str: str) -> Tuple[str, str]:
    ham = (ikili_str or "").strip()
    temiz = ham.replace(" - ", "/").replace("-", "/")
    parcalar = [p.strip() for p in temiz.split("/") if p.strip()]
    ev = parcalar[0] if len(parcalar) > 0 else ""
    dep = parcalar[1] if len(parcalar) > 1 else ""
    if not ev or not dep:
        raise ValueError("TAKIM_IKILISI 'Ev Sahibi / Deplasman' şeklinde girilmelidir.")
    return ev, dep


def _tarih_parse(tarih_str: str):
    s = (tarih_str or "").strip()
    if len(s.split(".")) == 2:
        s = f"{s}.2026"
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Geçersiz tarih: {tarih_str}")


def _utc_to_tr_date_saat(utc_str: str) -> Tuple[str, str]:
    if not utc_str:
        return "", ""
    try:
        dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(TR_TZ)
        return dt.date().isoformat(), dt.strftime("%H:%M")
    except Exception:
        return str(utc_str)[:10], ""


def _mac_tarihi_once_veya_esit_mi(match: dict, referans_tarih) -> bool:
    if not referans_tarih:
        return True
    utc_date = match.get("utcDate", "")
    if not utc_date:
        return True
    try:
        return datetime.fromisoformat(utc_date.replace("Z", "+00:00")).astimezone(TR_TZ).date() <= referans_tarih
    except ValueError:
        return True


def _isim_eslesir_mi(aday_adi: str, aranan_adi: str) -> bool:
    a = (aday_adi or "").lower().strip()
    b = (aranan_adi or "").lower().strip()
    return bool(b) and ((b in a) or (a in b))


def gunun_maclarini_getir(api_key: str, lig_kodu: str, tarih_str: str, force_refresh: bool = False) -> List[dict]:
    hedef_tarih = _tarih_parse(tarih_str)
    kod = (lig_kodu or "AUTO").strip().upper()
    d_from = (hedef_tarih - timedelta(days=1)).isoformat()
    d_to = (hedef_tarih + timedelta(days=1)).isoformat()
    target_iso = hedef_tarih.isoformat()

    matches: List[dict] = []
    if kod and kod not in ("AUTO", "ALL"):
        matches = _api_get(api_key, f"/competitions/{kod}/matches", {"dateFrom": d_from, "dateTo": d_to}, force_refresh).get("matches", [])
    else:
        try:
            matches = _api_get(api_key, "/matches", {"dateFrom": d_from, "dateTo": d_to}, force_refresh).get("matches", [])
        except Exception:
            for code in FREE_CODES:
                try:
                    c_data = _api_get(api_key, f"/competitions/{code}/matches", {"dateFrom": d_from, "dateTo": d_to}, force_refresh)
                    for m in c_data.get("matches", []):
                        m.setdefault("competition", {})["code"] = code
                        matches.append(m)
                except Exception:
                    continue

    liste = []
    for idx, m in enumerate(matches):
        d_tr, saat_tr = _utc_to_tr_date_saat(m.get("utcDate", ""))
        if d_tr != target_iso:
            continue
        code = (m.get("competition") or {}).get("code") or (kod if kod not in ("AUTO", "ALL") else "")
        h_name = (m.get("homeTeam") or {}).get("name", "Ev")
        a_name = (m.get("awayTeam") or {}).get("name", "Dep")
        ft = (m.get("score") or {}).get("fullTime") or {}
        ek = (
            f"({ft['home']}-{ft['away']})"
            if m.get("status") == "FINISHED" and ft.get("home") is not None and ft.get("away") is not None
            else f"[{saat_tr or m.get('status') or 'TBD'}]"
        )
        prefix = f"[{code}] " if kod in ("AUTO", "ALL") and code else ""
        liste.append({"id": str(m.get("id") or f"{code}_{idx}"), "code": code, "home": h_name, "away": a_name, "saat": saat_tr, "label": f"{prefix}{h_name} - {a_name} {ek}"})
    liste.sort(key=lambda x: (x["code"], x["saat"], x["label"]))
    return liste


def _mac_ve_lig_bul(api_key, lig_kodu, ev_adi, dep_adi, hedef_tarih, force_refresh=False):
    kod = (lig_kodu or "").strip().upper()
    d_from = (hedef_tarih - timedelta(days=2)).isoformat()
    d_to = (hedef_tarih + timedelta(days=2)).isoformat()
    endpoint = f"/competitions/{kod}/matches" if (kod and kod != "AUTO") else "/matches"
    aday_maclar = _api_get(api_key, endpoint, {"dateFrom": d_from, "dateTo": d_to}, force_refresh).get("matches", [])

    for m in aday_maclar:
        if _isim_eslesir_mi(m.get("homeTeam", {}).get("name", ""), ev_adi) and _isim_eslesir_mi(m.get("awayTeam", {}).get("name", ""), dep_adi):
            comp = m.get("competition", {})
            return m, comp.get("code") or (kod if kod != "AUTO" else "UNKNOWN"), comp.get("id")
    for m in aday_maclar:
        if _isim_eslesir_mi(m.get("homeTeam", {}).get("name", ""), ev_adi) or _isim_eslesir_mi(m.get("awayTeam", {}).get("name", ""), dep_adi):
            comp = m.get("competition", {})
            return m, comp.get("code") or (kod if kod != "AUTO" else "UNKNOWN"), comp.get("id")
    raise ValueError(f"Maç bulunamadı ({ev_adi} vs {dep_adi}, {d_from}..{d_to}).")


def _takim_mac_sonucu(match, team_id):
    if match.get("status") != "FINISHED":
        return None
    ft = match.get("score", {}).get("fullTime", {})
    hg, ag = ft.get("home"), ft.get("away")
    if None in (hg, ag):
        return None
    h_id, a_id = match.get("homeTeam", {}).get("id"), match.get("awayTeam", {}).get("id")
    if team_id == h_id:
        gf, ga, opp_id = hg, ag, a_id
    elif team_id == a_id:
        gf, ga, opp_id = ag, hg, h_id
    else:
        return None
    return {"sonuc": "W" if gf > ga else ("D" if gf == ga else "L"), "gf": gf, "ga": ga, "opp_id": opp_id}


def _tarihe_gore_tablo_olustur(comp_matches, fallback_table, referans_tarih=None):
    takimlar = {}
    for row in fallback_table or []:
        t_info = row.get("team", {})
        if t_info.get("id") is not None:
            takimlar[t_info["id"]] = {"team": t_info, "playedGames": 0, "won": 0, "draw": 0, "lost": 0, "goalsFor": 0, "goalsAgainst": 0, "goalDifference": 0, "points": 0}
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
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
                takimlar[tid] = {"team": t_info, "playedGames": 0, "won": 0, "draw": 0, "lost": 0, "goalsFor": 0, "goalsAgainst": 0, "goalDifference": 0, "points": 0}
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
    sirali = sorted(takimlar.values(), key=lambda r: (r["points"], r["goalDifference"], r["goalsFor"], r.get("team", {}).get("name") or ""), reverse=True)
    for idx, rec in enumerate(sirali, start=1):
        rec["position"] = idx
    return sirali


def _son_n_mac_form(comp_matches, team_id, n_mac, referans_tarih):
    kayitlar = [(m.get("utcDate", ""), _takim_mac_sonucu(m, team_id)) for m in comp_matches if m.get("status") == "FINISHED" and _mac_tarihi_once_veya_esit_mi(m, referans_tarih)]
    kayitlar = [(d, r) for d, r in kayitlar if r]
    kayitlar.sort(key=lambda x: x[0])
    son_n = [r for _, r in kayitlar[-max(1, n_mac):]]
    if not son_n:
        return None
    return {"say": len(son_n), "gf_avg": sum(x["gf"] for x in son_n) / len(son_n), "ga_avg": sum(x["ga"] for x in son_n) / len(son_n), "form_str": "".join(x["sonuc"] for x in son_n)}


def _poisson_pmf(k, lam):
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, form_w, opts):
    h_p, a_p = max(1, h_row.get("playedGames", 1)), max(1, a_row.get("playedGames", 1))
    s_h_gf, s_h_ga = (h_row.get("goalsFor", 0) or 0) / h_p, (h_row.get("goalsAgainst", 0) or 0) / h_p
    s_a_gf, s_a_ga = (a_row.get("goalsFor", 0) or 0) / a_p, (a_row.get("goalsAgainst", 0) or 0) / a_p
    n_h_gf, n_h_ga = (h_son_n["gf_avg"], h_son_n["ga_avg"]) if h_son_n else (s_h_gf, s_h_ga)
    n_a_gf, n_a_ga = (a_son_n["gf_avg"], a_son_n["ga_avg"]) if a_son_n else (s_a_gf, s_a_ga)

    eff_h_gf = s_h_gf * (1 - form_w) + n_h_gf * form_w
    eff_h_ga = s_h_ga * (1 - form_w) + n_h_ga * form_w
    eff_a_gf = s_a_gf * (1 - form_w) + n_a_gf * form_w
    eff_a_ga = s_a_ga * (1 - form_w) + n_a_ga * form_w

    lig_ort = max(0.8, ((s_h_gf + s_a_gf) / 2.0) or 1.35)
    lam_h = ((eff_h_gf * eff_a_ga) / lig_ort) * (1.0 + opts["dep_def_eksik"])
    lam_a = ((eff_a_gf * eff_h_ga) / lig_ort) * (1.0 + opts["ev_def_eksik"])
    stil_kayma = (-0.12 if (opts["ev_yuksek_hat"] and opts["dep_hizli_gecis"]) else 0.0) + (0.12 if (opts["dep_yuksek_hat"] and opts["ev_hizli_gecis"]) else 0.0)
    lam_h, lam_a = max(0.15, lam_h * (1.0 + stil_kayma)), max(0.15, lam_a * (1.0 - stil_kayma))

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
    return {"p_ev": round(p_h / top * 100, 1), "p_ber": round(p_d / top * 100, 1), "p_dep": round(p_a / top * 100, 1), "xg_ev": round(lam_h, 2), "xg_dep": round(lam_a, 2), "n_h_gf": n_h_gf, "n_h_ga": n_h_ga, "n_a_gf": n_a_gf, "n_a_ga": n_a_ga}


def _son_iki_saha_maci(comp_matches, team_id, saha, referans_tarih):
    filtreli = []
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue
        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_id, a_id = h_info.get("id"), a_info.get("id")
        h_name, a_name = h_info.get("shortName") or h_info.get("name", "Ev"), a_info.get("shortName") or a_info.get("name", "Dep")
        if (saha == "ev" and h_id == team_id) or (saha == "dep" and a_id == team_id):
            filtreli.append((m.get("utcDate", ""), f"{h_name} {hg}-{ag} {a_name}"))
    filtreli.sort(key=lambda x: x[0])
    return [x for _, x in filtreli[-2:]]


def _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, team_id, opp_team_id, referans_tarih):
    m8 = m9 = iy_b = 0
    t_o, o_o = set(), set()
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        rt, ro = _takim_mac_sonucu(m, team_id), _takim_mac_sonucu(m, opp_team_id)
        if rt:
            t_o.add(rt["opp_id"])
        if ro:
            o_o.add(ro["opp_id"])
    ortak = t_o & o_o
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht, h_ft, a_ft = ht.get("home"), ht.get("away"), ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue
        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id and a_id in ortak:
            t_ht, o_ht, t_ft, o_ft = h_ht, a_ht, h_ft, a_ft
        elif team_id == a_id and h_id in ortak:
            t_ht, o_ht, t_ft, o_ft = a_ht, h_ht, a_ft, h_ft
        else:
            continue
        if t_ht == o_ht:
            iy_b += 1
            if t_ft > o_ft:
                if t_ft - o_ft == 1:
                    m8 += 1
                elif t_ft - o_ft >= 2:
                    m9 += 1
    return m8, m9, iy_b


def _sezon_iy_2y_istatistik(comp_matches, team_id, referans_tarih):
    toplam = iy_onde = iy_gf = 0
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        ht = m.get("score", {}).get("halfTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        if None in (h_ht, a_ht):
            continue
        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id:
            t_ht, o_ht = h_ht, a_ht
        elif team_id == a_id:
            t_ht, o_ht = a_ht, h_ht
        else:
            continue
        toplam += 1
        iy_gf += t_ht
        if t_ht > o_ht:
            iy_onde += 1
    return {"toplam": toplam, "iy_onde": iy_onde, "iy_onde_oran": round(iy_onde / toplam * 100, 1) if toplam else 0.0, "iy_gf_avg": round(iy_gf / toplam, 2) if toplam else 0.0}


def _ortak_rakip_ilk4_analizi(comp_matches, team_id, opp_team_id, referans_tarih):
    t_all, o_all = {}, {}
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        rt, ro = _takim_mac_sonucu(m, team_id), _takim_mac_sonucu(m, opp_team_id)
        if rt:
            t_all.setdefault(rt["opp_id"], []).append(rt)
        if ro:
            o_all.setdefault(ro["opp_id"], []).append(ro)
    ortak = set(t_all) & set(o_all)

    def ozet(kayit):
        ms = w = d = gf = ga = puan = 0
        for oid in ortak:
            for item in kayit.get(oid, []):
                ms += 1
                gf += item["gf"]
                ga += item["ga"]
                if item["sonuc"] == "W":
                    w += 1
                    puan += 3
                elif item["sonuc"] == "D":
                    d += 1
                    puan += 2
        return {"mac_say": ms, "w": w, "d": d, "gf": gf, "ga": ga, "ort_gf": gf / ms if ms else 0.0, "ort_ga": ga / ms if ms else 0.0, "puan": puan}

    return len(ortak), ozet(t_all), ozet(o_all)


def _uc_adimli_karar_motoru(a_label, b_label, h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg, h_m5, a_m5, h_m8, h_m9, a_m8, a_m9, h_iy, a_iy):
    ga_fark = abs(h_ga_avg - a_ga_avg)
    ber_aday = ga_fark <= 0.20
    if ber_aday:
        adim1 = ("BERABERLİK ADAYI (0.20 Fark Kuralı Aktif)", "#34d399")
    else:
        adim1 = ("TARAF MAÇI / YENEN-YENİLEN ADAYI (0.20 Fark Aşıldı)", "#38bdf8")

    m5_u = "A" if h_m5 > a_m5 else ("B" if a_m5 > h_m5 else "ESIT")
    m3_a = (1 if h_gf_avg > a_gf_avg else 0) + (1 if h_ga_avg < a_ga_avg else 0)
    m3_b = (1 if a_gf_avg > h_gf_avg else 0) + (1 if a_ga_avg < h_ga_avg else 0)
    m3_u = "A" if m3_a > m3_b else ("B" if m3_b > m3_a else "ESIT")
    if m5_u == "A" and m3_u == "A":
        adim2 = (f"AĞIR BASAN: {a_label} (M5 + M3)", "#34d399")
    elif m5_u == "B" and m3_u == "B":
        adim2 = (f"AĞIR BASAN: {b_label} (M5 + M3)", "#34d399")
    elif m5_u in ("A", "B"):
        adim2 = (f"ÖNE ÇIKAN: {a_label if m5_u == 'A' else b_label} (M5 Önde)", "#fbbf24")
    elif m3_u in ("A", "B"):
        adim2 = (f"ÖNE ÇIKAN: {a_label if m3_u == 'A' else b_label} (M3 Üstün)", "#fbbf24")
    else:
        adim2 = ("TAM DENGE", "#94a3b8")

    h35, a35 = h_iy["iy_onde_oran"] >= 35.0, a_iy["iy_onde_oran"] >= 35.0
    dest_a = (1 if h_m5 > a_m5 else 0) + m3_a + (1 if (h_m8 + h_m9) > (a_m8 + a_m9) else 0)
    dest_b = (1 if a_m5 > h_m5 else 0) + m3_b + (1 if (a_m8 + a_m9) > (h_m8 + h_m9) else 0)
    iy2 = a_label if dest_a >= dest_b else b_label
    if h35 and a35:
        kisa = f"(Tahmini) İlk Yarı: Dengesiz | İkinci Yarı: / MS: {'0 (0.20)' if ber_aday else iy2}"
    elif h35:
        kisa = f"(Tahmini) İlk Yarı: {a_label} | İkinci Yarı: / MS: {'0 (0.20)' if ber_aday else iy2}"
    elif a35:
        kisa = f"(Tahmini) İlk Yarı: {b_label} | İkinci Yarı: / MS: {'0 (0.20)' if ber_aday else iy2}"
    else:
        kisa = f"(Tahmini) İlk Yarı: 0 | İkinci Yarı: / MS: {'0 (0.20)' if ber_aday else iy2}"

    # 0.20 kuralı: fark <= 0.20 ise yeşil ışık + GÜÇLÜ; aksi halde skor/destek farkına göre karar ver
    guclu = ber_aday or (abs(dest_a - dest_b) >= 2)
    sinyal = "GÜÇLÜ" if guclu else "ZAYIF"
    renk = "#34d399" if guclu else "#fbbf24"
    fark_yon = "<= 0.20" if ber_aday else "> 0.20"

    return {
        "adim1_baslik": adim1[0],
        "adim1_renk": adim1[1],
        "adim1_detay": f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {ga_fark:.2f} ({fark_yon})",
        "adim2_baslik": adim2[0],
        "adim2_renk": adim2[1],
        "adim2_detay": f"M5: +{h_m5} vs +{a_m5} | Atılan: {h_gf_avg:.2f} vs {a_gf_avg:.2f}",
        "adim3_baslik": f"{kisa} [{sinyal}]",
        "adim3_renk": renk,
        "adim3_detay": f"İY>=%35: {a_label} %{h_iy['iy_onde_oran']} | {b_label} %{a_iy['iy_onde_oran']}",
        "sinyal_etiketi": f"SİNYAL: {sinyal}",
    }


def tam_analiz(payload: dict) -> dict:
    api_key = (payload.get("api_key") or DEFAULT_API_KEY).strip()
    lig_kodu = (payload.get("lig_kodu") or DEFAULT_LIG_KODU).strip().upper()
    ikili = (payload.get("takim_ikilisi") or DEFAULT_TAKIM_IKILISI).strip()
    tarih_str = (payload.get("tarih") or DEFAULT_TARIH).strip()
    hafta_girisi = int(payload.get("hafta") or DEFAULT_HAFTA)
    son_n_mac = int(payload.get("son_n_mac") or DEFAULT_SON_N_MAC)
    form_w = float(payload.get("form_agirligi") if payload.get("form_agirligi") is not None else DEFAULT_FORM_AGIRLIGI)
    force_refresh = bool(payload.get("force_refresh", False))
    opts = {
        "ev_yuksek_hat": bool(payload.get("ev_yuksek_hat", DEFAULT_EV_YUKSEK_HAT)),
        "ev_hizli_gecis": bool(payload.get("ev_hizli_gecis", DEFAULT_EV_HIZLI_GECIS)),
        "dep_yuksek_hat": bool(payload.get("dep_yuksek_hat", DEFAULT_DEP_YUKSEK_HAT)),
        "dep_hizli_gecis": bool(payload.get("dep_hizli_gecis", DEFAULT_DEP_HIZLI_GECIS)),
        "ev_def_eksik": float(payload.get("ev_def_eksik") if payload.get("ev_def_eksik") is not None else DEFAULT_EV_SAVUNMA_EKSIK),
        "dep_def_eksik": float(payload.get("dep_def_eksik") if payload.get("dep_def_eksik") is not None else DEFAULT_DEP_SAVUNMA_EKSIK),
    }

    ev_g, dep_g = _takim_ikilisi_ayir(ikili)
    hedef_tarih = _tarih_parse(tarih_str)
    mac, tespit_lig, _ = _mac_ve_lig_bul(api_key, lig_kodu, ev_g, dep_g, hedef_tarih, force_refresh)
    standings_data = _api_get(api_key, f"/competitions/{tespit_lig}/standings", force_refresh=force_refresh)
    raw_table = next((st.get("table", []) for st in standings_data.get("standings", []) if st.get("type") == "TOTAL"), [])
    comp_matches = _api_get(api_key, f"/competitions/{tespit_lig}/matches", force_refresh=force_refresh).get("matches", [])
    table = _tarihe_gore_tablo_olustur(comp_matches, raw_table, hedef_tarih)

    hafta_no = hafta_girisi if hafta_girisi > 0 else mac.get("matchday", 0)
    home_info, away_info = mac.get("homeTeam", {}), mac.get("awayTeam", {})
    home_id, away_id = home_info.get("id"), away_info.get("id")
    a_label, b_label = f"A: {home_info.get('name', ev_g)}", f"B: {away_info.get('name', dep_g)}"
    pos_map = {r.get("team", {}).get("id"): r.get("position") for r in table}
    row_map = {r.get("team", {}).get("id"): r for r in table}
    h_row, a_row = row_map.get(home_id, {}), row_map.get(away_id, {})
    h_pos, a_pos = pos_map.get(home_id, 99), pos_map.get(away_id, 99)
    h_p, a_p = max(1, h_row.get("playedGames", 1)), max(1, a_row.get("playedGames", 1))
    h_w, a_w = h_row.get("won", 0), a_row.get("won", 0)
    h_d, a_d = h_row.get("draw", 0), a_row.get("draw", 0)
    h_gf, a_gf = h_row.get("goalsFor", 0), a_row.get("goalsFor", 0)
    h_ga, a_ga = h_row.get("goalsAgainst", 0), a_row.get("goalsAgainst", 0)
    h_gf_avg, a_gf_avg = h_gf / h_p, a_gf / a_p
    h_ga_avg, a_ga_avg = h_ga / h_p, a_ga / a_p

    puan_ev = puan_ber = puan_dep = 100.0
    detaylar = [f"M1: Saha avantajı -> {a_label} (+1)"]
    puan_ev += 1.0
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            puan_ev += 1.0
            detaylar.append(f"M1: Sıra farkı > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            puan_dep += 1.0
            detaylar.append(f"M1: Sıra farkı > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")
    if h_d > a_d:
        puan_ev += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({h_d} vs {a_d}) -> {a_label} (+1)")
    elif a_d > h_d:
        puan_dep += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({a_d} vs {h_d}) -> {b_label} (+1)")
    if h_gf_avg > a_gf_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Maç başı atılan gol ({h_gf_avg:.2f} vs {a_gf_avg:.2f}) -> {a_label} (+1)")
    elif a_gf_avg > h_gf_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Maç başı atılan gol ({a_gf_avg:.2f} vs {h_gf_avg:.2f}) -> {b_label} (+1)")
    if h_ga_avg < a_ga_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Maç başı yenilen gol ({h_ga_avg:.2f} vs {a_ga_avg:.2f}) -> {a_label} (+1)")
    elif a_ga_avg < h_ga_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Maç başı yenilen gol ({a_ga_avg:.2f} vs {h_ga_avg:.2f}) -> {b_label} (+1)")
    if abs(h_p - a_p) <= 1 and abs(h_ga - a_ga) >= 4:
        detaylar.append(f"M4: {'A' if h_ga < a_ga else 'B'} Defans iyi ({min(h_ga, a_ga)} vs {max(h_ga, a_ga)})")

    def ortak_puan(tid, oid_r):
        tm, om = {}, {}
        for m in comp_matches:
            if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, hedef_tarih):
                continue
            rt, ro = _takim_mac_sonucu(m, tid), _takim_mac_sonucu(m, oid_r)
            if rt:
                tm.setdefault(rt["opp_id"], []).append(rt["sonuc"])
            if ro:
                om.setdefault(ro["opp_id"], []).append(ro["sonuc"])
        ortak = set(tm) & set(om)
        return sum(3 if s == "W" else (2 if s == "D" else 0) for oid in ortak for s in tm[oid]), len(ortak)

    h_m5, h_os = ortak_puan(home_id, away_id)
    a_m5, a_os = ortak_puan(away_id, home_id)
    puan_ev += h_m5
    puan_dep += a_m5
    detaylar.extend([f"M5 ({a_label}): {h_os} ortak rakip -> (+{h_m5})", f"M5 ({b_label}): {a_os} ortak rakip -> (+{a_m5})"])
    if abs(h_w - a_w) > 2 and abs(h_d - a_d) > 2:
        if h_w > a_w and h_d > a_d:
            puan_ev += 2.0
            detaylar.append(f"M6: G ve B farkı > 2 -> {a_label} (+2)")
        elif a_w > h_w and a_d > h_d:
            puan_dep += 2.0
            detaylar.append(f"M6: G ve B farkı > 2 -> {b_label} (+2)")
    for tid, lbl, tpos, td, tga, is_h in [(home_id, a_label, h_pos, h_d, h_ga_avg, True), (away_id, b_label, a_pos, a_d, a_ga_avg, False)]:
        uygun = sum(1 for ur in table if ur.get("position", 99) < tpos and td > ur.get("draw", 0) and tga < (ur.get("goalsAgainst", 0) / max(1, ur.get("playedGames", 1))))
        if uygun >= 2:
            if is_h:
                puan_ev += 1.0
            else:
                puan_dep += 1.0
            detaylar.append(f"M7: Üstteki {uygun} takıma göre avantaj -> {lbl} (+1)")

    h_m8, h_m9, h_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, home_id, away_id, hedef_tarih)
    a_m8, a_m9, a_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, away_id, home_id, hedef_tarih)
    puan_ev += h_m8 + h_m9
    puan_dep += a_m8 + a_m9
    detaylar.extend([
        f"M8 ({a_label}): {h_iy_b} İY beraberliğinden 1 fark -> (+{h_m8})",
        f"M9 ({a_label}): {h_iy_b} İY beraberliğinden 2+ fark -> (+{h_m9})",
        f"M8 ({b_label}): {a_iy_b} İY beraberliğinden 1 fark -> (+{a_m8})",
        f"M9 ({b_label}): {a_iy_b} İY beraberliğinden 2+ fark -> (+{a_m9})",
    ])

    h_sn = _son_n_mac_form(comp_matches, home_id, son_n_mac, hedef_tarih)
    a_sn = _son_n_mac_form(comp_matches, away_id, son_n_mac, hedef_tarih)
    prob = _olasilik_ve_xg_hesapla(h_row, a_row, h_sn, a_sn, form_w, opts)
    h_iy = _sezon_iy_2y_istatistik(comp_matches, home_id, hedef_tarih)
    a_iy = _sezon_iy_2y_istatistik(comp_matches, away_id, hedef_tarih)
    karar = _uc_adimli_karar_motoru(a_label, b_label, h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg, h_m5, a_m5, h_m8, h_m9, a_m8, a_m9, h_iy, a_iy)

    ortak_say, h_ort, a_ort = _ortak_rakip_ilk4_analizi(comp_matches, home_id, away_id, hedef_tarih)
    ortak_detay = [
        f"M5 (Ortak Rakip): {ortak_say} rakip | {a_label}: {h_ort['mac_say']} maç ({h_ort['puan']}p) | {b_label}: {a_ort['mac_say']} maç ({a_ort['puan']}p)",
        f"Ortak Gol Ort: {a_label} {h_ort['ort_gf']:.2f}/{h_ort['ort_ga']:.2f} | {b_label} {a_ort['ort_gf']:.2f}/{a_ort['ort_ga']:.2f}",
    ]
    if abs(h_ort["puan"] - a_ort["puan"]) > 5:
        ortak_detay.append(f"M5->1: Ortak puan farkı > 5 -> {a_label if h_ort['puan'] > a_ort['puan'] else b_label} (+1)")
    if h_ort["d"] != a_ort["d"]:
        ortak_detay.append(f"M5->2: Ortak beraberlik fazla -> {a_label if h_ort['d'] > a_ort['d'] else b_label} (+1)")
    if h_ort["mac_say"] and a_ort["mac_say"]:
        if h_ort["ort_gf"] != a_ort["ort_gf"]:
            ortak_detay.append(f"M5->3: Ortak atılan gol -> {a_label if h_ort['ort_gf'] > a_ort['ort_gf'] else b_label} (+1)")
        if h_ort["ort_ga"] != a_ort["ort_ga"]:
            ortak_detay.append(f"M5->3: Ortak yenilen gol -> {a_label if h_ort['ort_ga'] < a_ort['ort_ga'] else b_label} (+1)")

    return {
        "baslik": f"{a_label} vs {b_label}",
        "lig": tespit_lig,
        "hafta": hafta_no,
        "tarih": hedef_tarih.strftime("%d.%m.%Y"),
        "puan_ev": round(puan_ev, 1),
        "puan_ber": round(puan_ber, 1),
        "puan_dep": round(puan_dep, 1),
        "prob": prob,
        "karar": karar,
        "detaylar": detaylar,
        "ortak_detay": ortak_detay,
        "form_ev": h_sn or {"form_str": "YOK", "gf_avg": 0, "ga_avg": 0},
        "form_dep": a_sn or {"form_str": "YOK", "gf_avg": 0, "ga_avg": 0},
        "saha_son2": {
            "ev_ic": _son_iki_saha_maci(comp_matches, home_id, "ev", hedef_tarih),
            "ev_dep": _son_iki_saha_maci(comp_matches, home_id, "dep", hedef_tarih),
            "dep_ic": _son_iki_saha_maci(comp_matches, away_id, "ev", hedef_tarih),
            "dep_dep": _son_iki_saha_maci(comp_matches, away_id, "dep", hedef_tarih),
        },
        "ek_ev": f"{a_label} İY beraberlik {h_iy_b} ({h_m8}:{h_m9}) = {h_m8 + h_m9} puan",
        "ek_dep": f"{b_label} İY beraberlik {a_iy_b} ({a_m8}:{a_m9}) = {a_m8 + a_m9} puan",
    }


HTML_PAGE = """<!doctype html>
<html lang="tr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Analizpay 5 — M1–M9</title>
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; font-family: 'Segoe UI', system-ui, sans-serif; background: #070d19; color: #f8fafc; }
    .topbar { max-width: 560px; margin: 12px auto 0; padding: 12px; background: #0b1324; border: 1px solid #233352; border-radius: 14px; }
    .stack { display: flex; flex-direction: column; gap: 8px; }
    input, select, button { width: 100%; padding: 10px 12px; border-radius: 9px; border: 1px solid #334155; background: #0f172a; color: #f8fafc; font-size: 13.5px; }
    button { cursor: pointer; font-weight: 700; }
    .btn-getir { background: #0f766e; border-color: #14b8a6; }
    .btn-analiz { background: #2563eb; border-color: #3b82f6; }
    .status { margin-top: 8px; font-size: 12px; color: #93c5fd; }
    .status.err { color: #fca5a5; background: rgba(239, 68, 68, 0.14); border: 1px solid #ef4444; padding: 8px 10px; border-radius: 8px; }
    .pano { max-width: 560px; margin: 12px auto 28px; padding: 16px; background: #0f172a; border: 1px solid #334155; border-radius: 14px; line-height: 1.6; }
    .box { padding: 14px; background: #1e293b; border: 1px solid #334155; border-radius: 10px; margin-bottom: 14px; }
    .head { display: flex; flex-direction: column; gap: 6px; border-bottom: 1px solid #334155; padding-bottom: 10px; margin-bottom: 12px; }
    .title { font-size: 16px; font-weight: 700; color: #f8fafc; }
    .meta { font-size: 12px; color: #94a3b8; background: #0f172a; padding: 6px 10px; border-radius: 7px; }
    .kpi { padding: 11px 13px; background: #0f172a; border-radius: 9px; margin-bottom: 9px; border-left: 4px solid #60a5fa; }
    .kpi-lbl { font-size: 11px; color: #94a3b8; text-transform: uppercase; }
    .kpi-val { font-size: 18px; font-weight: 700; margin-top: 2px; }
    .kpi-ev { border-left-color: #60a5fa; color: #60a5fa; }
    .kpi-ber { border-left-color: #fbbf24; color: #fbbf24; }
    .kpi-dep { border-left-color: #34d399; color: #34d399; }
    .tahmin { padding: 12px 14px; background: #0f172a; border-left: 4px solid #34d399; border-radius: 9px; margin-bottom: 10px; }
    .badge { display: inline-block; margin-top: 7px; font-size: 12px; font-weight: 700; color: #34d399; background: rgba(52, 211, 153, 0.14); padding: 4px 10px; border-radius: 6px; }
    .step { padding: 12px 14px; background: #0f172a; border-left: 4px solid #38bdf8; border-radius: 9px; margin-bottom: 10px; }
    .step-lbl { font-size: 11px; font-weight: 700; color: #38bdf8; margin-bottom: 3px; }
    .step-title { font-size: 14.5px; font-weight: 700; color: #f8fafc; }
    .step-sub { font-size: 12px; color: #cbd5e1; margin-top: 3px; }
    .m-line { padding: 8px 12px; margin-bottom: 7px; border-radius: 7px; background: rgba(15, 23, 42, 0.85); border-left: 3px solid #64748b; font-size: 13px; color: #e2e8f0; }
    .m1 { border-left-color: #3b82f6; color: #93c5fd; }
    .m2 { border-left-color: #8b5cf6; color: #c4b5fd; }
    .m3 { border-left-color: #f59e0b; color: #fde68a; background: rgba(245, 158, 11, 0.12); }
    .m4 { border-left-color: #06b6d4; color: #67e8f9; }
    .m5 { border-left-color: #10b981; color: #6ee7b7; background: rgba(16, 185, 129, 0.12); }
    .m6 { border-left-color: #ec4899; color: #f9a8d4; }
    .m7 { border-left-color: #f97316; color: #fdba74; }
    .m89 { border-left-color: #ef4444; color: #fca5a5; background: rgba(239, 68, 68, 0.11); }
    .sec-title { font-size: 14px; font-weight: 700; color: #f8fafc; margin-bottom: 10px; text-transform: uppercase; }
    .saha-card { padding: 12px 14px; background: #1e293b; border-radius: 10px; margin-bottom: 12px; border-top: 3px solid #60a5fa; }
    .saha-card.dep { border-top-color: #34d399; }
    .saha-sub { font-size: 12px; color: #94a3b8; margin-top: 8px; }
    .saha-item { font-size: 13px; color: #e2e8f0; padding: 3px 0; }
    .ek { margin-top: 10px; padding-top: 10px; border-top: 1px solid #334155; font-size: 13px; color: #cbd5e1; }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="stack">
      <select id="lig_kodu">{% for lbl, code in lig_secenekleri %}<option value="{{ code }}">{{ lbl }}</option>{% endfor %}</select>
      <input id="tarih" value="{{ default_tarih }}" placeholder="GG.AA.YYYY" />
      <select id="mac_secici"><option value="">Önce Maçları Getir</option></select>
      <input id="api_key" type="password" value="{{ default_api_key }}" placeholder="API Key" />
      <button class="btn-getir" id="btn_getir" type="button">Maçları Getir</button>
      <button class="btn-analiz" id="btn_analiz" type="button">Analizi Çalıştır</button>
    </div>
    <details style="margin-top:8px;font-size:12px;color:#94a3b8;">
      <summary>Stil ve Eksik Ayarları</summary>
      <div class="stack" style="margin-top:8px;">
        <label><input type="checkbox" id="ev_yuksek_hat" /> Ev Yüksek Hat</label>
        <label><input type="checkbox" id="ev_hizli_gecis" checked /> Ev Hızlı Geçiş</label>
        <label><input type="checkbox" id="dep_yuksek_hat" checked /> Dep Yüksek Hat</label>
        <label><input type="checkbox" id="dep_hizli_gecis" /> Dep Hızlı Geçiş</label>
        <input id="ev_def_eksik" type="number" step="0.01" value="0.05" />
        <input id="dep_def_eksik" type="number" step="0.01" value="0.10" />
      </div>
    </details>
    <div class="status" id="durum">Hazır — Maçları Getir'e bas</div>
  </div>

  <div class="pano" id="pano"></div>

  <script>
    let maclar = [];
    const $ = id => document.getElementById(id);
    const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
    const setStatus = (msg, isErr = false) => {
      const el = $("durum");
      el.textContent = msg;
      el.className = isErr ? "status err" : "status";
    };
    const mClass = line => {
      if (line.startsWith("M1:")) return "m1";
      if (line.startsWith("M2:")) return "m2";
      if (line.startsWith("M3:")) return "m3";
      if (line.startsWith("M4")) return "m4";
      if (line.startsWith("M5")) return "m5";
      if (line.startsWith("M6:")) return "m6";
      if (line.startsWith("M7:")) return "m7";
      if (line.startsWith("M8") || line.startsWith("M9")) return "m89";
      return "";
    };
    const listHtml = arr => (arr && arr.length) ? arr.map(x => `<div class="saha-item">• ${esc(x)}</div>`).join("") : `<div class="saha-item" style="color:#64748b;">Kayıtlı maç yok</div>`;

    async function maclariGetir() {
      setStatus("Maçlar getiriliyor...");
      try {
        const qs = new URLSearchParams({ api_key: $("api_key").value, lig_kodu: $("lig_kodu").value, tarih: $("tarih").value });
        const res = await fetch("/api/matches?" + qs);
        const j = await res.json();
        if (!j.ok) { setStatus("Hata: " + j.error, true); return; }
        maclar = j.matches || [];
        $("mac_secici").innerHTML = maclar.length ? maclar.map((m, i) => `<option value="${i}">${esc(m.label)}</option>`).join("") : `<option value="">Bu tarihte maç yok</option>`;
        setStatus(`${maclar.length} maç bulundu.`);
        if (maclar.length) analizCalistir();
      } catch (err) {
        setStatus("Bağlantı hatası: " + err.message, true);
      }
    }

    async function analizCalistir() {
      const m = maclar[Number($("mac_secici").value || 0)];
      const ikili = m ? `${m.home} / ${m.away}` : "{{ default_ikili }}";
      const lig = ($("lig_kodu").value === "AUTO" && m && m.code) ? m.code : $("lig_kodu").value;
      setStatus(`Analiz ediliyor: ${ikili}...`);
      try {
        const res = await fetch("/api/analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            api_key: $("api_key").value, lig_kodu: lig, tarih: $("tarih").value, takim_ikilisi: ikili,
            ev_yuksek_hat: $("ev_yuksek_hat").checked, ev_hizli_gecis: $("ev_hizli_gecis").checked,
            dep_yuksek_hat: $("dep_yuksek_hat").checked, dep_hizli_gecis: $("dep_hizli_gecis").checked,
            ev_def_eksik: $("ev_def_eksik").value, dep_def_eksik: $("dep_def_eksik").value
          })
        });
        const j = await res.json();
        if (!j.ok) { setStatus("Hata: " + j.error, true); return; }
        const d = j.data;
        setStatus(`Tamamlandı: ${d.baslik} (${d.lig})`);

        const mLines = (d.detaylar || []).map(x => `<div class="m-line ${mClass(x)}">${esc(x)}</div>`).join("");
        const ortakLines = (d.ortak_detay || []).map(x => `<div class="m-line m5">${esc(x)}</div>`).join("");

        $("pano").innerHTML = `
          <div class="box">
            <div class="head">
              <div class="title">${esc(d.baslik)}</div>
              <div class="meta">Lig: ${esc(d.lig)} | Hafta: ${esc(d.hafta)} | Tarih: ${esc(d.tarih)}</div>
            </div>
            <div class="kpi kpi-ev"><div class="kpi-lbl">Ev Sahibi Puan</div><div class="kpi-val">${esc(d.puan_ev)}</div></div>
            <div class="kpi kpi-ber"><div class="kpi-lbl">Beraberlik Baz</div><div class="kpi-val">${esc(d.puan_ber)}</div></div>
            <div class="kpi kpi-dep"><div class="kpi-lbl">Deplasman Puan</div><div class="kpi-val">${esc(d.puan_dep)}</div></div>
            <div class="tahmin" style="border-left-color:${esc(d.karar.adim3_renk)}">
              <div class="kpi-lbl">İY / 2Y Tahmini</div>
              <div class="step-title">${esc(d.karar.adim3_baslik)}</div>
              <div class="badge" style="color:${esc(d.karar.adim3_renk)}">${esc(d.karar.sinyal_etiketi)}</div>
            </div>
            <div style="font-size:13px;color:#cbd5e1;">
              <strong style="color:#38bdf8;">Olasılık (Poisson):</strong> Ev <b>%${esc(d.prob.p_ev)}</b> | Beraberlik <b>%${esc(d.prob.p_ber)}</b> | Dep <b>%${esc(d.prob.p_dep)}</b> • <strong style="color:#f472b6;">xG:</strong> ${esc(d.prob.xg_ev)} - ${esc(d.prob.xg_dep)}
            </div>
            <div style="font-size:12px;color:#94a3b8;margin-top:6px;">
              <b>Form:</b> Ev [${esc(d.form_ev.form_str)}] | Dep [${esc(d.form_dep.form_str)}]
            </div>
          </div>

          <div class="box">
            <div class="sec-title">3 Adımlı Karar Özeti</div>
            <div class="step" style="border-left-color:${esc(d.karar.adim1_renk)}">
              <div class="step-lbl" style="color:${esc(d.karar.adim1_renk)}">1. ADIM — 0.20 FARK KURALI & BERABERLİK FİLTRESİ</div>
              <div class="step-title">${esc(d.karar.adim1_baslik)}</div>
              <div class="step-sub">${esc(d.karar.adim1_detay)}</div>
            </div>
            <div class="step" style="border-left-color:${esc(d.karar.adim2_renk)}">
              <div class="step-lbl" style="color:${esc(d.karar.adim2_renk)}">2. ADIM — M5 + M3 TAÇLANDIRMA</div>
              <div class="step-title">${esc(d.karar.adim2_baslik)}</div>
              <div class="step-sub">${esc(d.karar.adim2_detay)}</div>
            </div>
            <div class="step" style="border-left-color:${esc(d.karar.adim3_renk)}">
              <div class="step-lbl" style="color:${esc(d.karar.adim3_renk)}">3. ADIM — İY / 2Y KURAL</div>
              <div class="step-title">${esc(d.karar.adim3_baslik)}</div>
              <div class="step-sub">${esc(d.karar.adim3_detay)}</div>
            </div>
          </div>

          <div class="box">
            <div class="sec-title">M1 – M9 Kriter Dökümü</div>
            ${mLines}
            <div class="ek"><div>${esc(d.ek_ev)}</div><div>${esc(d.ek_dep)}</div></div>
          </div>

          <div class="box">
            <div class="sec-title" style="color:#38bdf8;">Ortak Rakip Derin Analizi</div>
            ${ortakLines}
          </div>

          <div class="saha-card">
            <div style="font-weight:700;color:#60a5fa;">Ev Sahibi</div>
            <div class="saha-sub">Kendi Sahası Son 2 Maç:</div>${listHtml(d.saha_son2.ev_ic)}
            <div class="saha-sub">Deplasman Son 2 Maç:</div>${listHtml(d.saha_son2.ev_dep)}
          </div>
          <div class="saha-card dep">
            <div style="font-weight:700;color:#34d399;">Deplasman</div>
            <div class="saha-sub">Kendi Sahası Son 2 Maç:</div>${listHtml(d.saha_son2.dep_ic)}
            <div class="saha-sub">Deplasman Son 2 Maç:</div>${listHtml(d.saha_son2.dep_dep)}
          </div>
        `;
      } catch (err) {
        setStatus("Bağlantı hatası: " + err.message, true);
      }
    }

    $("btn_getir").onclick = maclariGetir;
    $("btn_analiz").onclick = analizCalistir;
    $("mac_secici").onchange = analizCalistir;
  </script>
</body>
</html>
"""


@app.get("/")
def home():
    return render_template_string(
        HTML_PAGE,
        lig_secenekleri=LIG_SECENEKLERI,
        default_api_key=DEFAULT_API_KEY,
        default_tarih=DEFAULT_TARIH,
        default_ikili=DEFAULT_TAKIM_IKILISI,
    )


@app.get("/api/matches")
def api_matches():
    try:
        return jsonify({"ok": True, "matches": gunun_maclarini_getir(request.args.get("api_key", ""), request.args.get("lig_kodu", "AUTO"), request.args.get("tarih", DEFAULT_TARIH))})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/analyze")
def api_analyze():
    try:
        return jsonify({"ok": True, "data": tam_analiz(request.get_json(force=True, silent=True) or {})})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
