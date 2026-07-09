import os
from datetime import datetime, timezone

import requests
import streamlit as st
import plotly.graph_objects as go
from dotenv import load_dotenv

if __name__ == "__main__" and not st.runtime.exists():
    # `python app.py`로 직접 실행됐을 때 자기 자신을 `streamlit run`으로 재실행한다.
    import sys
    from streamlit.web import cli as stcli

    sys.argv = ["streamlit", "run", os.path.abspath(__file__), *sys.argv[1:]]
    sys.exit(stcli.main())

load_dotenv()

st.set_page_config(page_title="오늘 나가도 될까", page_icon="🌤", layout="centered")

# OpenWeatherMap 날씨 상태 코드 그룹 (https://openweathermap.org/weather-conditions)
SEVERE_IDS = set(range(200, 233)) | {502, 503, 504, 522, 531, 602, 622, 771, 781}

# 환경부 대기환경기준 등급 경계값 (㎍/㎥) 기준으로 점수 앵커를 잡음
PM10_ANCHORS = [(0, 100), (30, 80), (80, 60), (150, 40), (300, 0)]
PM25_ANCHORS = [(0, 100), (15, 80), (35, 60), (75, 40), (150, 0)]

BASE_GEO_URL = "https://api.openweathermap.org/geo/1.0/direct"
BASE_WEATHER_URL = "https://api.openweathermap.org/data/2.5/weather"
BASE_FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
BASE_AIR_URL = "https://api.openweathermap.org/data/2.5/air_pollution"


def get_api_key() -> str:
    """.env(OWM_API_KEY)를 우선 사용하고, 없으면 세션에만 보관된 값을 사용한다.
    입력받은 키를 파일에 쓰거나 로그로 남기지 않는다."""
    env_key = os.getenv("OWM_API_KEY", "")
    if env_key:
        return env_key
    return st.session_state.get("owm_key_runtime", "")


def geocode(name: str, api_key: str):
    params = {"q": name, "limit": 5, "appid": api_key}
    res = requests.get(BASE_GEO_URL, params=params, timeout=10)
    if res.status_code == 401:
        raise PermissionError("API 키가 아직 활성화되지 않았거나 잘못되었습니다.")
    res.raise_for_status()
    return res.json() or []


def fetch_current_weather(lat: float, lon: float, api_key: str):
    params = {"lat": lat, "lon": lon, "appid": api_key, "units": "metric", "lang": "kr"}
    res = requests.get(BASE_WEATHER_URL, params=params, timeout=10)
    if res.status_code == 401:
        raise PermissionError("API 키가 아직 활성화되지 않았거나 잘못되었습니다.")
    res.raise_for_status()
    return res.json()


def fetch_today_forecast(lat: float, lon: float, api_key: str, current_dt: int, tz_offset: int):
    """3시간 간격 예보 중 '오늘'에 해당하는 항목만 걸러서 강수확률(pop) 최댓값과 온도 범위를 뽑는다."""
    params = {"lat": lat, "lon": lon, "appid": api_key, "units": "metric", "lang": "kr"}
    res = requests.get(BASE_FORECAST_URL, params=params, timeout=10)
    if res.status_code == 401:
        raise PermissionError("API 키가 아직 활성화되지 않았거나 잘못되었습니다.")
    res.raise_for_status()
    data = res.json()

    today_local = datetime.fromtimestamp(current_dt + tz_offset, tz=timezone.utc).date()
    todays_items = [
        item for item in data.get("list", [])
        if datetime.fromtimestamp(item["dt"] + tz_offset, tz=timezone.utc).date() == today_local
    ]
    if not todays_items:
        todays_items = data.get("list", [])[:2]

    pop_max = max((item.get("pop", 0) for item in todays_items), default=0) * 100
    temp_min = min((item["main"]["temp_min"] for item in todays_items), default=None)
    temp_max = max((item["main"]["temp_max"] for item in todays_items), default=None)
    return {"pop_max": round(pop_max), "temp_min": temp_min, "temp_max": temp_max}


def pm_to_score(value: float, anchors):
    if value <= anchors[0][0]:
        return anchors[0][1]
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if value <= x1:
            ratio = (value - x0) / (x1 - x0)
            return y0 + (y1 - y0) * ratio
    return anchors[-1][1]


def fetch_air_quality(lat: float, lon: float, api_key: str):
    params = {"lat": lat, "lon": lon, "appid": api_key}
    res = requests.get(BASE_AIR_URL, params=params, timeout=10)
    if res.status_code == 401:
        raise PermissionError("API 키가 아직 활성화되지 않았거나 잘못되었습니다.")
    res.raise_for_status()
    comp = res.json()["list"][0]["components"]
    pm10 = comp.get("pm10", 0)
    pm25 = comp.get("pm2_5", 0)
    score_pm10 = pm_to_score(pm10, PM10_ANCHORS)
    score_pm25 = pm_to_score(pm25, PM25_ANCHORS)
    return {"pm10": round(pm10, 1), "pm25": round(pm25, 1), "score": round(min(score_pm10, score_pm25))}


def calc_weather_score(feels_like, wind_speed, precip_prob, weather_id):
    score = 100.0
    if feels_like < 15:
        score -= (15 - feels_like) * 2.2
    elif feels_like > 26:
        score -= (feels_like - 26) * 2.5
    score -= precip_prob * 0.6
    if wind_speed > 8:
        score -= (wind_speed - 8) * 3
    if weather_id in SEVERE_IDS:
        score -= 30
    return max(0, min(100, round(score)))


def combine_score(weather_score, air):
    if air is None:
        return weather_score
    return max(0, min(100, round(weather_score * 0.6 + air["score"] * 0.4)))


def status_for(score: int):
    if score >= 80:
        return "좋음", "#3E7A5C"
    if score >= 60:
        return "보통", "#7C8F42"
    if score >= 40:
        return "주의", "#C08A2E"
    return "나쁨", "#A6402A"


def build_gauge(score: int, color: str):
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=score,
            number={"font": {"size": 48}},
            gauge={
                "axis": {"range": [0, 100], "tickwidth": 1},
                "bar": {"color": color, "thickness": 0.35},
                "steps": [
                    {"range": [0, 40], "color": "#F7DCD3"},
                    {"range": [40, 60], "color": "#F3E1C4"},
                    {"range": [60, 80], "color": "#E4EAD1"},
                    {"range": [80, 100], "color": "#D6E6DC"},
                ],
                "threshold": {"line": {"color": "#202A22", "width": 3}, "thickness": 0.75, "value": score},
            },
        )
    )
    fig.update_layout(height=280, margin=dict(t=20, b=10, l=20, r=20))
    return fig


st.title("오늘 나가도 될까")
st.caption("날씨 + 미세먼지 모두 OpenWeatherMap API 키 1개로 연동됩니다.")

api_key = get_api_key()

if not api_key:
    with st.expander("API 키 입력 (이번 세션에서만 사용됩니다)", expanded=True):
        st.caption(
            "권장 방법: 프로젝트 폴더에 `.env` 파일을 만들고 "
            "`OWM_API_KEY=발급받은키` 한 줄을 넣어두면 자동으로 읽어옵니다. "
            "`.env`는 `.gitignore`에 포함되어 있어 커밋되지 않습니다."
        )
        temp_key = st.text_input("OpenWeatherMap API 키 (임시 입력)", type="password")
        if temp_key:
            st.session_state["owm_key_runtime"] = temp_key
            api_key = temp_key
            st.rerun()

if not api_key:
    st.info("API 키를 설정하면 관측을 시작할 수 있어요.", icon="🔑")
    st.stop()

city = st.text_input("지역명을 입력하세요", placeholder="예: Seoul, Busan, Jeju")
search_clicked = st.button("관측하기", type="primary")

if "results" not in st.session_state:
    st.session_state.results = []

if search_clicked and city.strip():
    try:
        st.session_state.results = geocode(city.strip(), api_key)
    except PermissionError as e:
        st.error(str(e))
        st.session_state.results = []
    except requests.RequestException:
        st.error("지역 검색에 실패했습니다. 다시 시도해주세요.")
        st.session_state.results = []
    if search_clicked and not st.session_state.results and city.strip():
        st.warning("검색 결과가 없습니다. 영문 지역명으로 시도해보세요 (예: Seoul).")

results = st.session_state.results

selected = None
if results:
    options = [
        f"{r['name']}{', ' + r['state'] if r.get('state') else ''} ({r['country']})"
        for r in results
    ]
    idx = st.selectbox("결과 중 선택", range(len(options)), format_func=lambda i: options[i])
    selected = results[idx]
elif not city.strip():
    selected = {"lat": 37.5665, "lon": 126.9780, "name": "Seoul", "state": "", "country": "KR"}
    st.caption("지역을 검색하지 않으면 기본값(서울)으로 표시됩니다.")

if selected:
    try:
        with st.spinner("관측 중..."):
            current = fetch_current_weather(selected["lat"], selected["lon"], api_key)
            forecast = fetch_today_forecast(
                selected["lat"], selected["lon"], api_key,
                current["dt"], current["timezone"],
            )
            air = None
            air_error = None
            try:
                air = fetch_air_quality(selected["lat"], selected["lon"], api_key)
            except PermissionError as e:
                air_error = str(e)
            except requests.RequestException:
                air_error = "미세먼지 데이터를 불러오지 못했습니다."
    except PermissionError as e:
        st.error(str(e))
        st.stop()
    except requests.RequestException:
        st.error("날씨 데이터를 불러오지 못했습니다. 잠시 후 다시 시도해주세요.")
        st.stop()

    feels_like = current["main"]["feels_like"]
    wind_speed = current["wind"]["speed"]
    weather_id = current["weather"][0]["id"]
    description = current["weather"][0]["description"]
    precip_prob = forecast["pop_max"]

    weather_score = calc_weather_score(feels_like, wind_speed, precip_prob, weather_id)
    final_score = combine_score(weather_score, air)
    label, color = status_for(final_score)

    loc_name = f"{selected['name']}{', ' + selected.get('state', '') if selected.get('state') else ''}"
    st.subheader(f"{loc_name} 관측 결과")

    st.plotly_chart(build_gauge(final_score, color), use_container_width=True)
    st.markdown(f"### {final_score}점 · **{label}**")

    if air is not None:
        st.caption(f"날씨 점수 {weather_score}점 + 미세먼지 점수 {air['score']}점을 6:4로 합산한 종합 지수입니다.")
    else:
        st.caption(f"체감 {round(feels_like)}°C, {description}, 강수확률 {precip_prob}% 기준 날씨 점수만 반영된 지수입니다.")
        if air_error:
            st.warning(air_error)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("체감온도", f"{round(feels_like)}°C")
    if forecast["temp_min"] is not None:
        col2.metric("일교차", f"{round(forecast['temp_min'])}° / {round(forecast['temp_max'])}°")
    else:
        col2.metric("일교차", "정보 없음")
    col3.metric("강수확률", f"{precip_prob}%")
    col4.metric("바람", f"{wind_speed:.1f} m/s")

    st.caption(f"날씨 상태: {description}")

    if air is not None:
        col5, col6 = st.columns(2)
        col5.metric("PM10", f"{air['pm10']} ㎍/㎥")
        col6.metric("PM2.5", f"{air['pm25']} ㎍/㎥")