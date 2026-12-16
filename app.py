import os
import re
from datetime import datetime
from difflib import SequenceMatcher
import requests
from flask import Flask, request, render_template_string

app = Flask(__name__)

API_BASE = "https://api.football-data.org/v4"

HTML_PAGE = """
<!doctype html>
<html lang="tr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Maç Analiz</title>
  <style>
    body { font-family: Arial, sans-serif; background: #0f172a; color: #f8fafc; margin: 0; padding: 16px; }
    .box { max-width: 680px; margin: 0 auto; background: #1e293b; padding: 16px; border-radius: 12px; }
    label { display: block; margin-top: 12px; font-size: 14px; color: #cbd5e1; }
    input, select, button { width: 100%; box-sizing: border-box; margin-top: 6px; padding: 12px; border-radius: 8px; border: 1px solid #334155; font-size: 16px; }
    input, select { background: #0f172a; color: #fff; }
    button { background: #16a34a; color: #fff; font-weight: bold; border: none; margin-top: 16px; cursor: pointer; }
    .sonuc { margin-top: 20px; padding: 14px; background: #0f172a; border-left: 4px solid #22c55e; border-radius: 8px; }
    .not { color: #fbbf24; font-size: 14px; margin-bottom: 8px; }
    .satir { margin: 6px 0; font-size: 15px; }
  </style>
</head>
<body>
  <div id="sonuc-ust"></div>
  <div class="box">
    <h2>Maç Analiz Ekranı</h2>
    <form method="POST">
      <label>Takım İkilisi (/ veya - ile)</label>
      <input type="text" name="takim_ikilisi" value="{{ takim_ikilisi }}" placeholder="Örn: Arsenal / Chelsea veya Arsenal - Chelsea" required>

      <label>Hedef Tarih (TARIH - YYYY-AA-GG)</label>
      <input type="date" name="tarih" value="{{ tarih }}" required>

      <label>Lig Kodu</label>
      <input type="text" name="lig_kodu" value="{{ lig_kodu }}" placeholder="Örn: PL, PD, BL1, SA, FL1, CL" required>

      <button type="submit">Analiz Et</button>
    </form>

    {% if sonuc %}
    <div class="sonuc">
      {% if sonuc.duzeltmeler %}
      <div class="not">Yazım düzeltmesi: {{ sonuc.duzeltmeler | join(" | ") }}</div>
      {% endif %}
      <div class="satir"><strong>Tarih Sınırı:</strong> {{ sonuc.tarih }} (bu tarihten önceki maçlar)</div>
      <div class="satir"><strong>Ev Sahibi:</strong> {{ sonuc.ev }} — İY Galibiyet Oranı: %{{ sonuc.ev_iy_oran }} | Maç Başı Yenen: {{ sonuc.ev_yenen_ort }}</div>
      <div class="satir"><strong>Deplasman:</strong> {{ sonuc.dep }} — İY Galibiyet Oranı: %{{ sonuc.dep_iy_oran }} | Maç Başı Yenen: {{ sonuc.dep_yenen_ort }}</div>
      <div class="satir"><strong>Savunma Farkı (2. Yarı):</strong> {{ sonuc.sav_fark }} {% if sonuc.beraberlik_adayi_020 %}<strong>(beraberlik_adayi_020 Aktif)</strong>{% endif %}</div>
      <div class="satir"><strong>İlk Yarı Kararı (%35 Eşik):</strong> {{ sonuc.iy_karar }}</div>
      <div class="satir"><strong>Genel Değerlendirme:</strong> {{ sonuc.genel_karar }}</div>
    </div>
    <script>
      document.getElementById("sonuc-ust").scrollIntoView({ behavior: "smooth" });
    </script>
    {% endif %}
  </div>
</body>
</html>
"""

def parcalari_ayir(ikili_metin):
    parcalar = re.split(r"[/\\-]", ikili_metin.strip())
    parcalar = [p.strip() for p in parcalar if p.strip()]
    if len(parcalar) >= 2:
        return parcalar[0], parcalar[1]
    return ikili_metin.strip(), ""

def en_yakin_takim(aranan, aday_listesi, esik=0.62):
    if not aranan or not aday_listesi:
        return aranan, False
    aranan_k = aranan.lower().strip()
    for aday in aday_listesi:
        if aranan_k == aday.lower() or aranan_k in aday.lower():
            return aday, (aday != aranan)
    en_iyi = None
    en_skor = 0.0
    for aday in aday_listesi:
        skor = SequenceMatcher(None, aranan_k, aday.lower()).ratio()
        if skor > en_skor:
            en_skor = skor
            en_iyi = aday
    if en_iyi and en_skor >= esik:
        return en_iyi, True
    return aranan, False

def onceki_maclari_getir(lig_kodu, hedef_tarih_str):
    api_key = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("FOOTBALL_DATA_API_KEY ortam değişkeni tanımlı değil.")
    headers = {"X-Auth-Token": api_key}
    url = f"{API_BASE}/competitions/{lig_kodu.strip().upper()}/matches"
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    data = resp.json()

    hedef_dt = datetime.strptime(hedef_tarih_str, "%Y-%m-%d").date()
    maclar = []
    for m in data.get("matches", []):
        if m.get("status") != "FINISHED":
            continue
        utc_date = m.get("utcDate", "")[:10]
        if not utc_date:
            continue
        mac_dt = datetime.strptime(utc_date, "%Y-%m-%d").date()
        if mac_dt < hedef_dt:
            maclar.append((mac_dt, m))
    maclar.sort(key=lambda x: x[0])
    return [m for _, m in maclar]

def takim_istatistik(takim_adi, maclar):
    iy_galibiyet = 0
    iy_mac = 0
    yenen_toplam = 0
    mac_sayisi = 0

    for m in maclar:
        ev_adi = m.get("homeTeam", {}).get("name", "")
        dep_adi = m.get("awayTeam", {}).get("name", "")
        ft = m.get("score", {}).get("fullTime", {})
        ht = m.get("score", {}).get("halfTime", {})

        if takim_adi == ev_adi:
            mac_sayisi += 1
            yenen_toplam += (ft.get("away") or 0)
            if ht.get("home") is not None and ht.get("away") is not None:
                iy_mac += 1
                if ht["home"] > ht["away"]:
                    iy_galibiyet += 1
        elif takim_adi == dep_adi:
            mac_sayisi += 1
            yenen_toplam += (ft.get("home") or 0)
            if ht.get("home") is not None and ht.get("away") is not None:
                iy_mac += 1
                if ht["away"] > ht["home"]:
                    iy_galibiyet += 1

    iy_oran = round((iy_galibiyet / iy_mac) * 100, 1) if iy_mac > 0 else 0.0
    yenen_ort = round(yenen_toplam / mac_sayisi, 2) if mac_sayisi > 0 else 0.0
    return iy_oran, yenen_ort

@app.route("/", methods=["GET", "POST"])
def index():
    takim_ikilisi = request.form.get("takim_ikilisi", "")
    tarih = request.form.get("tarih", datetime.now().strftime("%Y-%m-%d"))
    lig_kodu = request.form.get("lig_kodu", "PL").upper()
    sonuc = None

    if request.method == "POST":
        try:
            ham_ev, ham_dep = parcalari_ayir(takim_ikilisi)
            maclar = onceki_maclari_getir(lig_kodu, tarih)

            takim_havuzu = sorted({
                t for m in maclar
                for t in (m.get("homeTeam", {}).get("name"), m.get("awayTeam", {}).get("name"))
                if t
            })

            ev_adi, ev_duzeldi = en_yakin_takim(ham_ev, takim_havuzu)
            dep_adi, dep_duzeldi = en_yakin_takim(ham_dep, takim_havuzu)

            duzeltmeler = []
            if ev_duzeldi and ham_ev != ev_adi:
                duzeltmeler.append(f'"{ham_ev}" -> "{ev_adi}"')
            if dep_duzeldi and ham_dep != dep_adi:
                duzeltmeler.append(f'"{ham_dep}" -> "{dep_adi}"')

            ev_iy_oran, ev_yenen_ort = takim_istatistik(ev_adi, maclar)
            dep_iy_oran, dep_yenen_ort = takim_istatistik(dep_adi, maclar)

            sav_fark = round(abs(ev_yenen_ort - dep_yenen_ort), 2)
            beraberlik_adayi_020 = sav_fark <= 0.20

            if ev_iy_oran >= 35.0 and ev_iy_oran > dep_iy_oran:
                iy_karar = f"{ev_adi} (%35 üstü)"
            elif dep_iy_oran >= 35.0 and dep_iy_oran > ev_iy_oran:
                iy_karar = f"{dep_adi} (%35 üstü)"
            else:
                iy_karar = "%35 eşiğini geçen net favori yok"

            if beraberlik_adayi_020:
                genel_karar = "Savunma farkı <= 0.20: 2. yarı / maç sonu beraberlik adayı (beraberlik_adayi_020)"
            else:
                genel_karar = f"Savunma farkı {sav_fark} (0.20 üzerinde) — {iy_karar}"

            sonuc = {
                "tarih": tarih,
                "ev": ev_adi,
                "dep": dep_adi,
                "ev_iy_oran": ev_iy_oran,
                "dep_iy_oran": dep_iy_oran,
                "ev_yenen_ort": ev_yenen_ort,
                "dep_yenen_ort": dep_yenen_ort,
                "sav_fark": sav_fark,
                "beraberlik_adayi_020": beraberlik_adayi_020,
                "iy_karar": iy_karar,
                "genel_karar": genel_karar,
                "duzeltmeler": duzeltmeler,
            }
        except Exception as e:
            sonuc = {
                "tarih": tarih,
                "ev": takim_ikilisi,
                "dep": "",
                "ev_iy_oran": 0,
                "dep_iy_oran": 0,
                "ev_yenen_ort": 0,
                "dep_yenen_ort": 0,
                "sav_fark": 0,
                "beraberlik_adayi_020": False,
                "iy_karar": f"Hata: {e}",
                "genel_karar": "Ayarları veya lig/tarih bilgisini kontrol et.",
                "duzeltmeler": [],
            }

    return render_template_string(
        HTML_PAGE,
        takim_ikilisi=takim_ikilisi,
        tarih=tarih,
        lig_kodu=lig_kodu,
        sonuc=sonuc,
    )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
