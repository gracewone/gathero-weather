"""광주 다섯 구의 현재 날씨를 받아 data/weather.json 으로 저장한다. 게더로의 livesky.js 가 이 파일을 읽는다.

1순위: 기상청 API허브 (환경변수 KMA_AUTH_KEY 가 있을 때)
2순위: Open-Meteo (키가 없거나 기상청 호출이 실패했을 때)
한 구라도 둘 다 실패하면 기존 weather.json 을 그대로 두고 오류로 끝난다.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
OUT = Path(__file__).parent / "data" / "weather.json"

# 구 id: (위도, 경도, 기상청 격자 nx, ny). 구마다 게더로에 나오는 장소의 자리다
PLACES = {
    "donggu": (35.1467, 126.9203, 59, 74),    # 국립아시아문화전당
    "seogu": (35.1469, 126.8402, 58, 74),     # 김대중컨벤션센터
    "namgu": (35.1385, 126.9147, 59, 74),     # 양림동 선교사 사택
    "bukgu": (35.1826, 126.8894, 59, 75),     # 광주비엔날레
    "gwangsan": (35.1376, 126.7907, 57, 74),  # 광주송정역
}

KMA_URL = "https://apihub.kma.go.kr/api/typ02/openApi/VilageFcstInfoService_2.0/"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# (kind, label). kind 는 게임이 화면을 고르는 값, label 은 화면에 보이는 글자
CLEAR, PARTLY, CLOUDY = ("clear", "맑음"), ("cloudy", "구름많음"), ("cloudy", "흐림")
RAIN, SLEET, SNOW = ("rain", "비"), ("rain", "비/눈"), ("snow", "눈")
KMA_SKY = {1: CLEAR, 3: PARTLY, 4: CLOUDY}
KMA_PTY = {1: RAIN, 2: SLEET, 3: SNOW, 5: ("rain", "빗방울"), 6: SLEET, 7: ("snow", "눈날림")}


def get_json(url, params, tries=2):
    request = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(params),
        headers={"User-Agent": "weather-updater"},
    )
    for left in range(tries - 1, -1, -1):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError:
            raise  # 키나 활용신청 문제라 다시 해도 같다
        except Exception:
            if not left:
                raise


def kma_items(operation, base, nx, ny, key):
    data = get_json(KMA_URL + operation, {
        "authKey": key, "dataType": "JSON", "numOfRows": 100, "pageNo": 1,
        "base_date": base.strftime("%Y%m%d"), "base_time": base.strftime("%H%M"),
        "nx": nx, "ny": ny,
    })
    header = data["response"]["header"]
    if header["resultCode"] != "00":
        raise RuntimeError(f"기상청 응답 {header['resultCode']}: {header.get('resultMsg')}")
    return data["response"]["body"]["items"]["item"]


def number(value):
    """기상청은 관측값이 없으면 -900 이하의 값을 보낸다."""
    value = float(value)
    return None if value <= -900 else value


def from_kma(now, nx, ny, key):
    # 실황은 매시 정각 자료가 약 10분 뒤에 나온다. 여유를 두고 15분 전 기준으로 고른다.
    observed = (now - timedelta(minutes=15)).replace(minute=0, second=0, microsecond=0)
    obs = {i["category"]: number(i["obsrValue"]) for i in kma_items("getUltraSrtNcst", observed, nx, ny, key)}
    if obs.get("T1H") is None or obs.get("PTY") is None:
        raise RuntimeError("기상청 실황에 기온이나 강수형태가 없습니다")

    # 실황에는 하늘상태가 없어서, 매시 30분 발표되는 초단기예보의 가장 가까운 시각 값을 쓴다.
    issued = (now - timedelta(minutes=50)).replace(minute=30, second=0, microsecond=0)
    sky = [i for i in kma_items("getUltraSrtFcst", issued, nx, ny, key) if i["category"] == "SKY"]
    nearest = min(sky, key=lambda i: i["fcstDate"] + i["fcstTime"])
    kind, label = KMA_PTY.get(int(obs["PTY"])) or KMA_SKY[int(nearest["fcstValue"])]
    return {
        "kind": kind, "label": label, "temp": obs["T1H"], "humidity": obs.get("REH"),
        "rain": obs.get("RN1"), "wind": obs.get("WSD"),
        "observed": observed.isoformat(), "source": "기상청",
    }


def wmo(code):
    if code <= 1:
        return CLEAR
    if code == 2:
        return PARTLY
    if code == 3:
        return CLOUDY
    if code in (45, 48):
        return "cloudy", "안개"
    if code in (56, 57, 66, 67):
        return SLEET
    if code in (71, 73, 75, 77, 85, 86):
        return SNOW
    return RAIN


def from_open_meteo(places):
    """여러 곳을 한 번에 물어본다."""
    data = get_json(OPEN_METEO_URL, {
        "latitude": ",".join(str(p[0]) for p in places), "longitude": ",".join(str(p[1]) for p in places),
        "timezone": "Asia/Seoul", "wind_speed_unit": "ms",
        "current": "temperature_2m,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
    })
    return [open_meteo_item(place["current"]) for place in (data if isinstance(data, list) else [data])]


def open_meteo_item(current):
    kind, label = wmo(current["weather_code"])
    return {
        "kind": kind, "label": label, "temp": current["temperature_2m"],
        "humidity": current["relative_humidity_2m"], "rain": current["precipitation"],
        "wind": current["wind_speed_10m"],
        "observed": datetime.fromisoformat(current["time"]).replace(tzinfo=KST).isoformat(),
        "source": "Open-Meteo.com",
    }


def collect(now, key):
    grids = {}  # 동구와 남구처럼 격자가 같으면 한 번만 부른다
    for gu, (_, _, nx, ny) in PLACES.items():
        if key and (nx, ny) not in grids:
            try:
                grids[nx, ny] = from_kma(now, nx, ny, key)
            except Exception as error:
                print(f"::warning::{gu} 기상청 호출 실패, Open-Meteo로 대신합니다: {type(error).__name__}: {error}")
                grids[nx, ny] = None
    found = {gu: grids.get(place[2:]) for gu, place in PLACES.items()}
    missing = [gu for gu in PLACES if not found[gu]]
    if missing:
        found.update(zip(missing, from_open_meteo([PLACES[gu] for gu in missing]), strict=True))
    return [{"gu": gu, **found[gu]} for gu in PLACES]


def main():
    now = datetime.now(KST)
    try:
        items = collect(now, os.environ.get("KMA_AUTH_KEY", "").strip())
    except Exception as error:
        print(f"::error::날씨를 받지 못했습니다. 기존 파일은 그대로 둡니다: {type(error).__name__}: {error}")
        sys.exit(1)
    result = {"version": 1, "updated": now.isoformat(timespec="seconds"), "items": items}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
