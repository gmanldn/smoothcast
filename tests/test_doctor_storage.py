import doctor
import doctor_storage as ds


def test_default_when_unset(tmp_path):
    assert ds.storage(tmp_path / "none.json", tmp_path).status == doctor.PASS


def test_bad_choice_fails_with_fix(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"storage_folder": "relative"}')
    r = ds.storage(cfg, tmp_path / "app")
    assert r.status == doctor.FAIL and r.fix


def test_good_choice_passes(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"storage_folder": "%s"}' % (tmp_path / "ok"))
    assert ds.storage(cfg, tmp_path / "app").status in (doctor.PASS, doctor.WARN)
