"""Tests fuer die reinen Hilfsfunktionen der Web-App (app_helpers.py).

Anders als frueher testen diese Faelle den tatsaechlich ausgelieferten Code:
`app_helpers` ist frei von Streamlit-Abhaengigkeiten und damit importierbar,
waehrend `app.py` beim Import st.set_page_config() aufruft.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pytest
import trimesh

import app_helpers
import inlayer
import inlayer_project
from tests.conftest import binary_stl


class TestResolveSelection:
    """One rule for all three per-figure controls (recess, offsets, rotation)."""

    ALL = "Alle Figuren"  # the app's untranslated sentinel

    def test_all_figures_reads_first_writes_every(self):
        ids = ["a", "b", "c"]
        assert app_helpers.resolve_selection(self.ALL, ids, self.ALL) == (self.ALL, "a", ids)

    def test_single_selection_reads_and_writes_that_figure(self):
        assert app_helpers.resolve_selection("b", ["a", "b"], self.ALL) == ("b", "b", ["b"])

    def test_removed_figure_falls_back_to_all(self):
        """The selection itself is repaired, so the selectbox never sees a
        value that is no longer among its options."""
        assert app_helpers.resolve_selection("gone", ["a", "b"], self.ALL) == (self.ALL, "a", ["a", "b"])

    def test_first_figure_under_all_follows_the_upload(self):
        """Under "all figures" the reference is whatever figure is first now."""
        assert app_helpers.resolve_selection(self.ALL, ["b"], self.ALL)[1] == "b"

    def test_returned_target_list_is_a_copy(self):
        """The caller writes through the list; it must not alias fig_ids."""
        ids = ["a", "b"]
        app_helpers.resolve_selection(self.ALL, ids, self.ALL)[2].append("c")
        assert ids == ["a", "b"]

    def test_empty_figure_list_raises(self):
        with pytest.raises(ValueError):
            app_helpers.resolve_selection(self.ALL, [], self.ALL)


class TestFigureLabels:
    def test_repeated_names_get_a_counter(self):
        assert app_helpers.figure_labels(["model.stl", "a.stl", "model.stl"]) == [
            "model.stl", "a.stl", "model.stl (2)"
        ]

    def test_empty(self):
        assert app_helpers.figure_labels([]) == []


class TestAppliedFigureParams:
    STORED = {
        "a": {**app_helpers.FIGURE_DEFAULTS, "offset_x": 5.0, "rot_z": 90.0, "finger_recess_position": 0.5},
        "b": dict(app_helpers.FIGURE_DEFAULTS),
    }

    def test_values_per_figure_in_upload_order(self):
        applied = app_helpers.applied_figure_params(self.STORED, ["b", "a"], True, True, True)
        assert applied[1] == {"offset": (5.0, 0.0, 0.0), "rotation": (0.0, 0.0, 90.0),
                              "recess_position": 0.5}
        assert applied[0]["offset"] == (0.0, 0.0, 0.0)

    def test_disabled_features_count_as_zero(self):
        (a,) = app_helpers.applied_figure_params(self.STORED, ["a"], False, False, False)
        assert a == {"offset": (0.0, 0.0, 0.0), "rotation": (0.0, 0.0, 0.0), "recess_position": 0.0}

    def test_unknown_figure_gets_the_defaults(self):
        (x,) = app_helpers.applied_figure_params({}, ["new"], True, True, True)
        assert x["offset"] == (0.0, 0.0, 0.0) and x["recess_position"] == 0.0


class TestProjectSessionState:
    @staticmethod
    def _recipe():
        config = inlayer.Config(
            voxel_pitch=1.0, decimate_faces=5000, enable_finger_recesses=True,
        )
        sources = [
            inlayer_project.SourceIdentity("model.stl", inlayer_project.bytes_hash(data))
            for data in (b"first", b"second")
        ]
        return inlayer_project.new_project(
            config, sources,
            rotations=[(370.0, 45.0, 0.0), (0.0, 0.0, 90.0)],
            offsets=[(1.0, 2.0, 3.0), (-1.0, 0.0, 4.0)],
            recess_positions=[0.25, -0.5], figure_ids=["persistent-one", "persistent-two"],
        )

    def test_same_named_sources_map_to_upload_ids_only_once(self):
        values, stored = app_helpers.project_session_state(
            self._recipe(), ["temporary-upload-b", "temporary-upload-a"]
        )
        assert set(stored) == {"temporary-upload-a", "temporary-upload-b"}
        assert not {"persistent-one", "persistent-two"} & set(stored)
        first = stored["temporary-upload-b"]
        second = stored["temporary-upload-a"]
        assert (first["rot_x"], first["rot_y"], first["rot_z"]) == (370.0, 45.0, 0.0)
        assert (second["rot_x"], second["rot_y"], second["rot_z"]) == (0.0, 0.0, 90.0)
        assert (first["offset_x"], first["offset_y"], first["offset_z"]) == (1.0, 2.0, 3.0)
        assert (second["offset_x"], second["offset_y"], second["offset_z"]) == (-1.0, 0.0, 4.0)
        assert first["finger_recess_position"] == 0.25
        assert second["finger_recess_position"] == -0.5
        assert values["manual_offsets"] is True
        assert values["manual_rotations"] is True
        assert values["figure_gap"] == values["_sl_figure_gap"] == 2.0

    def test_global_and_individual_offsets_stay_separate_until_application(self):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(
            recipe.config, offset_x=2.0, offset_y=-1.0, offset_z=1.0,
        ))
        values, stored = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["_project_config_base"] == recipe.config
        assert [stored["first"][f"offset_{axis}"] for axis in "xyz"] == [1.0, 2.0, 3.0]
        assert [stored["second"][f"offset_{axis}"] for axis in "xyz"] == [-1.0, 0.0, 4.0]
        applied = app_helpers.applied_figure_params(
            stored, ["first", "second"], True, True, True, (2.0, -1.0, 1.0),
        )
        assert [figure["offset"] for figure in applied] == [(3.0, 1.0, 4.0), (1.0, -1.0, 5.0)]

    @pytest.mark.parametrize("shape,dimensions", [
        ("box", {"box_height": 30.0}),
        ("box", {"box_width": 50.0}),
        ("box", {"box_width": 50.0, "box_depth": 60.0}),
        ("cylinder", {"box_height": 30.0}),
        ("cylinder", {"box_diameter": 60.0}),
    ])
    def test_partial_active_box_dimensions_preserve_automatic_fields(self, shape, dimensions):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(recipe.config, box_shape=shape, **dimensions))
        values, _ = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["_project_config_base"] == recipe.config
        assert values["use_custom_box"] is True
        assert recipe.config.figure_gap is None

    @pytest.mark.parametrize("shape,dimensions", [
        ("box", {"box_diameter": 80.0}),
        ("cylinder", {"box_width": 80.0, "box_depth": 60.0}),
    ])
    def test_inactive_dimensions_do_not_enable_a_custom_box(self, shape, dimensions):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(recipe.config, box_shape=shape, **dimensions))
        values, _ = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["use_custom_box"] is False

    @pytest.mark.parametrize("shape,dimensions", [
        ("box", {"box_width": 50.0, "box_depth": 60.0, "box_height": 30.0}),
        ("cylinder", {"box_diameter": 60.0, "box_height": 30.0}),
    ])
    def test_complete_active_box_dimensions_are_preserved(self, shape, dimensions):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(recipe.config, box_shape=shape, **dimensions))
        values, _ = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["use_custom_box"] is True
        assert all(values[field] == value for field, value in dimensions.items())

    @pytest.mark.parametrize("field,value", [
        ("clearance", 0.25),
        ("decimate_faces", 1000),
        ("rotation", 12.5),
        ("offset", 0.5),
        ("finger_recess_position", 0.12),
    ])
    def test_values_outside_the_widget_palette_are_preserved_exactly(self, field, value):
        recipe = self._recipe()
        if field in inlayer.Config.__dataclass_fields__ and field != "finger_recess_position":
            recipe = replace(recipe, config=replace(recipe.config, **{field: value}))
        else:
            first = recipe.figures[0]
            changed = {"finger_recess_position": value} if field == "finger_recess_position" else {
                field: (value, *getattr(first, field)[1:]),
            }
            recipe = replace(recipe, figures=(replace(first, **changed), *recipe.figures[1:]))
        values, stored = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["_project_config_base"] == recipe.config
        assert stored["first"]["rot_x"] == recipe.figures[0].rotation[0]
        assert stored["first"]["offset_x"] == recipe.figures[0].offset[0]
        assert stored["first"]["finger_recess_position"] == recipe.figures[0].finger_recess_position
        assert values["_project_config_edits"] == {}
        exact_fields = values["_project_exact_figure_fields"]
        assert isinstance(exact_fields, dict)
        assert exact_fields["first"] == set(app_helpers.FIGURE_DEFAULTS)

    def test_extreme_valid_values_never_enter_widget_state(self):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(
            recipe.config, decimate_faces=10 ** 400, stl_unit_to_mm=1e308,
            clearance=1e308, figure_gap=1e308,
        ), figures=(replace(recipe.figures[0], rotation=(1e308, -1e308, 12.5),
                            offset=(1e308, -1e308, 0.5)), recipe.figures[1]))
        values, stored = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["_project_config_base"] == recipe.config
        assert values["decimate_faces"] == inlayer.Config.decimate_faces
        assert values["scale"] == inlayer.Config.stl_unit_to_mm
        assert stored["first"]["rot_x"] == 1e308
        assert stored["first"]["offset_y"] == -1e308

    def test_cancelling_global_and_individual_offsets_keep_the_feature_enabled(self):
        recipe = self._recipe()
        recipe = replace(recipe, config=replace(recipe.config, offset_x=1.0), figures=tuple(
            replace(figure, offset=(-1.0, 0.0, 0.0)) for figure in recipe.figures
        ))
        values, _ = app_helpers.project_session_state(recipe, ["first", "second"])
        assert values["manual_offsets"] is True


class TestPreviewCopy:
    def test_never_the_input_and_no_metadata(self):
        """Below the face budget decimate_mesh returns its input - the cache
        then held the whole inlay, metadata and all."""
        box = trimesh.creation.box(extents=[1, 1, 1])
        box.metadata["wall_check"] = {"big": "payload"}
        out = app_helpers.preview_copy(box, 10000)
        assert out is not box
        assert out.metadata == {}
        assert len(out.faces) == len(box.faces)

    def test_decimates_above_the_budget(self):
        sphere = trimesh.creation.icosphere(subdivisions=4)
        assert len(app_helpers.preview_copy(sphere, 500).faces) < len(sphere.faces)


class TestFileHash:
    def test_known_content(self, tmp_path):
        p = tmp_path / "a.bin"
        p.write_bytes(b"hello world")
        expected = hashlib.sha256(b"hello world").hexdigest()[:16]
        assert app_helpers.file_hash(str(p)) == expected

    def test_empty_file(self, tmp_path):
        p = tmp_path / "empty.bin"
        p.write_bytes(b"")
        expected = hashlib.sha256(b"").hexdigest()[:16]
        assert app_helpers.file_hash(str(p)) == expected

    def test_chunked_read_matches_whole_file(self, tmp_path):
        # Datei deutlich groesser als die Chunk-Groesse: das stueckweise Lesen
        # muss dasselbe Ergebnis liefern wie ein Hash ueber den Gesamtinhalt.
        data = bytes(range(256)) * 500  # ~128 KB, viele Chunks
        p = tmp_path / "big.bin"
        p.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()[:16]
        assert app_helpers.file_hash(str(p)) == expected

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(OSError):
            app_helpers.file_hash(str(tmp_path / "gibtsnicht.bin"))


class TestQuantizeAxisValue:
    def test_position_snaps_to_step(self):
        assert app_helpers.quantize_axis_value("offset_x", 12.4, 10.0) == 10.0
        assert app_helpers.quantize_axis_value("offset_x", 15.1, 10.0) == 20.0

    def test_position_keeps_negative_values(self):
        # Positionen duerfen negativ bleiben (anders als Rotationen).
        assert app_helpers.quantize_axis_value("offset_y", -12.0, 10.0) == -10.0

    def test_rotation_wraps_to_360(self):
        # 370 Grad snappt auf 360 und wird zu 0 normalisiert.
        assert app_helpers.quantize_axis_value("rot_z", 370.0, 45.0) == 0.0
        assert app_helpers.quantize_axis_value("rot_z", 360.0, 45.0) == 0.0

    def test_rotation_snaps_to_step(self):
        assert app_helpers.quantize_axis_value("rot_x", 44.0, 45.0) == 45.0
        assert app_helpers.quantize_axis_value("rot_x", 20.0, 45.0) == 0.0

    def test_rotation_negative_wraps_positive(self):
        # -45 Grad entspricht 315 Grad; das Ergebnis bleibt im Bereich [0, 360).
        assert app_helpers.quantize_axis_value("rot_x", -45.0, 45.0) == 315.0

    def test_rotation_result_always_in_range(self):
        for val in (-720.0, -180.0, 0.0, 180.0, 719.0):
            out = app_helpers.quantize_axis_value("rot_y", val, 45.0)
            assert 0.0 <= out < 360.0

    def test_invalid_step_raises(self):
        with pytest.raises(ValueError, match="step"):
            app_helpers.quantize_axis_value("rot_x", 10.0, 0.0)


class TestDecimateMesh:
    def test_reduces_face_count(self):
        sphere = trimesh.creation.icosphere(subdivisions=4)  # 5120 Faces
        target = 500
        out = app_helpers.decimate_mesh(sphere, target)
        # The requested count, not just "fewer": removing 1 % passed this test
        assert 0.9 * target <= len(out.faces) <= 1.1 * target

    def test_small_mesh_returned_unchanged(self):
        box = trimesh.creation.box(extents=[1, 1, 1])  # 12 Faces
        out = app_helpers.decimate_mesh(box, 10000)
        assert len(out.faces) == len(box.faces)

    def test_invalid_face_count_raises(self):
        box = trimesh.creation.box(extents=[1, 1, 1])
        with pytest.raises(ValueError, match="face_count"):
            app_helpers.decimate_mesh(box, 0)

    def test_nutzt_die_gesperrte_implementierung_aus_inlayer(self):
        """Kein zweiter Dezimier-Pfad: fast_simplification ist prozessglobal.

        Eine eigene Kopie in app_helpers wuerde am Lock in inlayer vorbeilaufen
        und bei parallelen Aufrufen dasselbe Mesh fuer verschiedene Figuren liefern.
        """
        import inlayer

        assert app_helpers.decimate_mesh is inlayer.decimate_mesh


class TestLoadPreviewMesh:
    def test_loads_stl_bytes(self, tmp_path):
        box = trimesh.creation.box(extents=[10, 10, 10])
        data = cast(bytes, box.export(file_type="stl"))
        out = app_helpers.load_preview_mesh(data, 1.0, "box.stl")
        assert len(out.faces) > 0

    def test_scale_is_applied(self):
        box = trimesh.creation.box(extents=[10, 10, 10])
        data = cast(bytes, box.export(file_type="stl"))
        out = app_helpers.load_preview_mesh(data, 2.0, "box.stl")
        # Skalierung verdoppelt die Kantenlaenge.
        assert out.extents[0] == pytest.approx(20.0, rel=1e-3)

    def test_scale_one_leaves_size(self):
        box = trimesh.creation.box(extents=[10, 10, 10])
        data = cast(bytes, box.export(file_type="stl"))
        out = app_helpers.load_preview_mesh(data, 1.0, "box.stl")
        assert out.extents[0] == pytest.approx(10.0, rel=1e-3)

    def test_scale_overflow_is_rejected_before_decimation(self, cube_stl_path, monkeypatch):
        def decimation_must_not_start(*_args, **_kwargs):
            raise AssertionError("decimation started")

        monkeypatch.setattr(app_helpers, "decimate_mesh", decimation_must_not_start)
        with np.errstate(over="ignore", invalid="ignore"):
            with pytest.raises(ValueError, match="cube.stl.*invalid coordinates"):
                app_helpers.load_preview_mesh(Path(cube_stl_path).read_bytes(), 1e308, "cube.stl")

    def test_large_mesh_is_decimated(self):
        sphere = trimesh.creation.icosphere(subdivisions=6)  # 81920 Faces
        assert len(sphere.faces) > app_helpers.PREVIEW_FACE_BUDGET
        data = cast(bytes, sphere.export(file_type="stl"))
        out = app_helpers.load_preview_mesh(data, 1.0, "box.stl")
        assert len(out.faces) < len(sphere.faces)

    @pytest.mark.parametrize("angle", [0.0, np.pi / 4])
    def test_flat_surface_can_be_previewed(self, angle):
        """Preview checks usable area; generation decides whether it forms a solid."""
        sheet = trimesh.Trimesh(
            vertices=[[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]],
            faces=[[0, 1, 2], [0, 2, 3]],
        )
        sheet.apply_transform(trimesh.transformations.rotation_matrix(angle, [1, 1, 1]))
        data = cast(bytes, sheet.export(file_type="stl"))
        out = app_helpers.load_preview_mesh(data, 1.0, "sheet.stl")
        assert len(out.faces) == 2
        assert out.area == pytest.approx(100.0)

    @pytest.mark.parametrize(
        "data",
        [b"", bytes(84), b"solid x\nendsolid x\n", bytes(range(256)) * 2,
         binary_stl(np.full((12, 3, 3), np.nan)),
         binary_stl(np.concatenate([trimesh.creation.box().triangles,
                                    [[[0, 0, 0], [1, 0, 0], [np.nan, 1, 0]]]])),
         binary_stl(np.ones((app_helpers.PREVIEW_FACE_BUDGET + 10, 3, 3)))],
        ids=["zero-bytes", "binary-header-only", "ascii-no-facets", "garbage", "all-nan",
             "one-nan-triangle", "decimates-to-empty"],
    )
    def test_empty_or_garbled_upload_names_the_file(self, data):
        """An empty mesh used to crash the preview on `mesh.bounds[0][0]`."""
        with pytest.raises(ValueError, match="upload.stl"):
            app_helpers.load_preview_mesh(data, 1.0, "upload.stl")


class TestBytesHash:
    def test_matches_file_hash_of_the_same_content(self, tmp_path):
        data = bytes(range(256)) * 100
        p = tmp_path / "x.bin"
        p.write_bytes(data)
        assert app_helpers.bytes_hash(data) == app_helpers.file_hash(str(p))

    def test_same_size_different_content_differs(self):
        """Name and size were the cache key; two 684-byte STLs collided."""
        assert app_helpers.bytes_hash(b"a" * 684) != app_helpers.bytes_hash(b"b" * 684)


class TestSceneLayout:
    def test_contains_expected_keys(self):
        layout = app_helpers.scene_layout(600)
        assert layout["height"] == 600
        assert layout["template"] == "plotly_dark"
        assert layout["scene"]["aspectmode"] == "data"

    def test_axis_titles_in_mm(self):
        scene = app_helpers.scene_layout(400)["scene"]
        assert scene["xaxis"]["title"] == "X (mm)"
        assert scene["yaxis"]["title"] == "Y (mm)"
        assert scene["zaxis"]["title"] == "Z (mm)"
