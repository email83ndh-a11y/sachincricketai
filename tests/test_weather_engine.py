from backend.ai_features import feature_weather_analysis


def test_feature_weather_analysis_returns_live_and_historical_data():
    weather = feature_weather_analysis("Wankhede Stadium", city="Mumbai")

    assert weather["venue"] == "Wankhede Stadium"
    assert "live" in weather
    live = weather["live"]
    assert "temperature_c" in live
    assert "humidity_pct" in live
    assert "wind_kph" in live
    assert "rain_probability" in live
    assert "dew_probability" in live
    assert "cloud_cover_pct" in live
    assert 0 <= live["dew_probability"] <= 100
    assert "message" in weather
