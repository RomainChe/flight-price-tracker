from conftest import quote

from tracker.models import dump_segments
from tracker.storage import append_quotes, load_quotes


def test_old_csv_without_segments_column_is_migrated_once(tmp_path):
    path = tmp_path / "prices.csv"
    old_header = "run_date,search,source,kind,origin,dest,return_from,return_to,depart_date,return_date,price,airlines,stops,duration_min,link,price_level,typical_low,typical_high"
    path.write_text(old_header + "\n2027-01-09,Japon,Test,aller-retour,BCN,NRT,NRT,BCN,2027-05-01,2027-05-11,800,,,,,,,\n", encoding="utf-8")
    detail = dump_segments([{"from": "BCN", "to": "NRT"}])
    append_quotes(path, [quote(700, segments=detail)])
    append_quotes(path, [quote(650, run_date="2027-01-11")])
    rows = load_quotes(path)
    assert [(q.price, q.segments) for q in rows] == [(800, ""), (700, detail), (650, "")]
    assert path.read_text(encoding="utf-8").splitlines()[0].endswith(",segments")
