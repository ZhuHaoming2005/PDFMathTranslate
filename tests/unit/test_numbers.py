import pytest

from pdftrans.translators.numbers import number_issue


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("128 samples in 24 seconds.", "耗时 24 秒，共 128 个样本。"),
        ("3.5%, 4.00 kg", "４公斤，３．５％"),
        ("1,234.5 m", "1.234,5 米"),
        ("12 345.0", "12,345"),
        ("1.4e-3", "0.0014"),
        ("−25 to +42", "-25 到 42"),
        ("12–14", "12-14"),
        ("{v1} <style id='42'>same</style> (cid:3)", "相同"),
        ("See https://example.org/doc123", "请参阅 https://example.org/doc456"),
        ("12 kg and 13 kg", "13 千克和 12 千克"),
        ("1, 2 and 3", "1，2 和 3"),
        ("0,123", "0.123"),
        ("10000 volunteers", "1万名志愿者"),
        ("2 million", "200 万"),
        ("2.5 billion", "25亿"),
        ("3 million mL", "300万毫升"),
        ("9 days", "9 天"),
        ("1 DAY", "1日"),
        ("1 km, 2 kg", "1千米和2千克"),
        ("2 kilograms and 3 metres", "3米，2公斤"),
        ("1,000 millilitres in 2 HOURS", "2小时内1000毫升"),
        ("1.2 trillion", "1.2 万亿"),
    ],
)
def test_equivalent_numbers(source, target):
    assert number_issue(source, target) is None


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("128 samples", "182 个样本"),
        ("24 seconds", "42 秒"),
        ("10% and 10%", "10%"),
        ("3.1e-5", "3.1e5"),
        ("-4.25", "+4.25"),
        ("12 kg in 5 s", "5 公斤，12 秒"),
        ("2 million participants", "2万名参与者"),
        ("2.3 亿", "2.3 million"),
        ("128 samples in 24 seconds", "0.4 分钟内采集了 182 个样本"),
        ("128 samples of 1,234 kg", "182 个样本，每个 1234 克"),
        ("1000 mL", "2 L"),
        ("14 days", "3周"),
        ("2 kg", "2克"),
        ("12 days at 15 kg", "0.5 小时，15 kg"),
        ("7 days, 7 days", "1 周"),
        ("7 days, 7 days, 5 kPa", "1 周，5 MPa"),
        ("2e-1000200 days", "3e-1000200 days"),
        ("2 million grams", "2万克"),
        ("15 millimeters", "1.4厘米"),
        ("30 micrograms", "30毫克"),
        ("2.1 mL", "210 μL"),
    ],
)
def test_changed_numbers(source, target):
    assert number_issue(source, target) == "number_changed"


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("1.5 kg", "1500 g"),
        ("2 groups", "两组"),
        ("5", "5%"),
        ("1.234", "1,234"),
        ("1,234 kg", "1234 克"),
        ("1234 g", "1,234 公斤"),
        ("14 days", "2 周"),
        ("1000 mL", "1 L"),
        ("30 ms", "0.03 s"),
        ("1 L", "1000000 微升"),
        ("1 µm", "0.001 mm"),
        ("5 kPa", "5 MPa"),
        ("12 XYZ", "12 ABC"),
        ("5 mPa", "5 MPa"),
    ],
)
def test_numbers_requiring_review(source, target):
    assert number_issue(source, target) == "number_review"
