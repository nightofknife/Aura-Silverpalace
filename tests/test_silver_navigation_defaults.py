"""Small PC map-selection tests. No installed mesh, game or Node process required."""
from pathlib import Path
from unittest.mock import patch

import pytest

from plans.silver_city.src.services import navigation_planner as planner

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"
V8 = PLAN / "data/extracted/pc-1.0.0.28/navigation-walk-v8"
V9 = V8.with_name("navigation-walk-v9")
V7 = V8.with_name("navigation-obstacles-v7")
ORIGINAL = PLAN / "data/extracted/pc-1.0.0.25/navigation"


@pytest.mark.parametrize("factory", [planner.NavigationPlanner, planner.FastestPlanner])
@pytest.mark.parametrize("source", [None, V8, V7, ORIGINAL])
def test_navigation_worker_receives_selected_directory(factory, source):
    expected = (source or V9).resolve()
    args = () if source is None else (source,)
    with patch.object(Path, "is_file", return_value=True), patch.object(planner.subprocess, "Popen") as worker:
        worker.return_value.stdout.readline.return_value = "{}\n"
        with factory(*args, rollout_workers=0) as nav:
            assert nav._data == expected
            assert Path(worker.call_args.args[0][-1]) == expected


@pytest.mark.parametrize("factory", [planner.NavigationPlanner, planner.FastestPlanner])
def test_missing_v9_never_selects_an_older_installation(factory):
    assert planner.DEFAULT_PC_NAVIGATION == V9
    assert planner._PC_DATA == V7  # source of the derived collision geometry
    missing = V9.resolve() / "navigation-index.json"
    with patch.object(Path, "is_file", lambda path: path != missing), patch.object(planner.subprocess, "Popen") as worker:
        with pytest.raises(FileNotFoundError, match="navigation-walk-v9"):
            factory(rollout_workers=0)
        worker.assert_not_called()


@pytest.mark.parametrize("source", [None, V8, V7])
def test_evaluation_selects_v9_unless_given_data(tmp_path, source):
    from tools import evaluate_silver_planner as evaluate

    cases = tmp_path / "cases.json"
    cases.write_text('[{"name":"offline"}]', encoding="utf-8")
    argv = ["evaluate", "--cases", str(cases), "--output", str(tmp_path / "unused.json")]
    if source:
        argv.extend(["--data", str(source)])
    with patch("sys.argv", argv), patch.object(evaluate, "RouteActor"), patch.object(evaluate, "MotionScorer"), \
            patch.object(evaluate, "FastestPlanner", side_effect=FileNotFoundError("offline probe")) as open_map:
        with pytest.raises(FileNotFoundError, match="offline probe"):
            evaluate.main()
        assert open_map.call_args.args[0] == (source or V9)


def test_desktop_bundles_the_same_map_and_traffic(tmp_path):
    from desktop import release

    node = tmp_path / "node.exe"
    (tmp_path / "LICENSE").touch()
    bundle = tmp_path / "_internal"
    bundle.mkdir()
    revision = "a"*64
    with patch.object(Path, "read_bytes", return_value=('{"mesh_revision":"' + revision + '"}').encode()), \
            patch.object(release.shutil, "which", return_value=str(node)), \
            patch.object(release.subprocess, "check_output", return_value="v22.0.0"), \
            patch.object(release.subprocess, "run"), patch.object(release.shutil, "copyfile"), \
            patch.object(release, "copy_navigation_file") as copy:
        release.navigation(tmp_path)
    copied = {Path(call.args[0]): Path(call.args[1]) for call in copy.call_args_list}
    assert not any(path.is_relative_to(V7) or path.is_relative_to(V8) for path in copied)
    for path in (V9 / "navigation-index.json", V9 / "navigation-anchors.json", V9 / "walk-main.detour",
                 V9 / "navigation-fixed-hooks.json", V9 / "navigation-fixed-hooks-type2.json",
                 V9 / "hook-map.json", PLAN / "data/traffic/sp_ow_main.npz",
                 PLAN / "data/terrain" / (revision + ".json.gz")):
        assert copied[path] == bundle / path.relative_to(release.ROOT)
