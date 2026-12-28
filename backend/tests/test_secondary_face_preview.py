# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for secondary character face slot preview (reference_image_K_face) and binding order."""

from __future__ import annotations

from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.models import (
    CameraAnglePreset,
    Character,
    FaceVisibilityMode,
    Framing,
    ReferenceSet,
    ShotType,
    update_shot_spec,
)

from songfilm_api import service


def test_preview_bound_references_supports_secondary_face_and_priority_order(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "Sec Face Preview", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    project = service.open_project(pid)
    # Create dummy reference panel files for lead + secondary character.
    lead_front = project.root / "references" / "lead_front.png"
    sec_front = project.root / "references" / "sec_front.png"
    sec_face = project.root / "references" / "sec_face.png"
    lead_front.parent.mkdir(parents=True, exist_ok=True)
    for p in (lead_front, sec_front, sec_face):
        p.write_bytes(b"png")

    with project.edit_manifest() as manifest:
        manifest.characters = {
            "lead": Character(
                name="Lead",
                references={"base": ReferenceSet(panels={"front": "references/lead_front.png"})},
            ),
            "partner": Character(
                name="Partner",
                references={
                    "base": ReferenceSet(
                        panels={
                            "front": "references/sec_front.png",
                            "face": "references/sec_face.png",
                        }
                    )
                },
            ),
        }
        shot = manifest.shots[0]
        shot.type = ShotType.PERFORMANCE
        # Wide, overhead, tight-insert, and non-frontal (e.g. intro silhouette) shots skip
        # secondary face slots at render time; pin explicit frontal medium staging so the test
        # stays deterministic under both mocked and --real-audio planning.
        frontal_prompt = "Medium shot of Lead and Partner facing the camera under neon lights"
        update_shot_spec(
            shot,
            framing=Framing.MEDIUM,
            camera_angle=CameraAnglePreset.EYE_LEVEL,
            face_visibility=FaceVisibilityMode.FRONTAL,
            still_scene=frontal_prompt,
            is_tight_insert=False,
        )
        shot.character = "lead"
        shot.characters = ["lead", "partner"]
        shot.still_prompt = frontal_prompt

    tpl = WorkflowTemplate(
        name="multi_ref_still",
        graph={"1": {}, "2": {}, "3": {}, "4": {}},
        bindings=WorkflowBindings(
            workflow="multi_ref_still.json",
            inputs={
                "reference_image": [Binding(node="1", field="image")],
                "set_image": [Binding(node="2", field="image")],
                "reference_image_2": [Binding(node="3", field="image")],
                "reference_image_2_face": [Binding(node="4", field="image")],
            },
        ),
    )

    manifest = project.load_manifest()
    pairs = service._preview_bound_reference_pairs(
        project, manifest, manifest.shots[0], tpl, plate_attached=True
    )
    assert [param for param, _ in pairs] == [
        "reference_image",
        "set_image",
        "reference_image_2",
        "reference_image_2_face",
    ]

    # Rear-view, side-profile, and silhouette staging (both typed ShotSpec and legacy spec-less
    # shots) must skip secondary frontal face panels.
    orig_spec = manifest.shots[0].spec
    for face_vis, prompt_text in (
        (FaceVisibilityMode.REAR, "Shot from behind, backs turned to the camera walking away"),
        (
            FaceVisibilityMode.PROFILE,
            "Side profile of Lead and Partner looking left across the stage",
        ),
        (
            FaceVisibilityMode.SILHOUETTE,
            "Dramatic backlit silhouette of Lead and Partner framed against stage fog",
        ),
    ):
        manifest.shots[0].still_prompt = prompt_text
        if orig_spec is not None:
            manifest.shots[0].spec = orig_spec.model_copy(
                update={"face_visibility": face_vis, "still_scene": prompt_text}
            )
        avoid_pairs = service._preview_bound_reference_pairs(
            project, manifest, manifest.shots[0], tpl, plate_attached=True
        )
        assert "reference_image_2_face" not in [p for p, _ in avoid_pairs]

    # Aliased target nodes must not be double-bound (4-tier order: all character
    # bodies precede set_image, so reference_image_2 wins node "2" over set_image).
    manifest.shots[0].still_prompt = "Lead and Partner facing camera"
    manifest.shots[0].spec = (
        orig_spec.model_copy(
            update={
                "face_visibility": FaceVisibilityMode.FRONTAL,
                "still_scene": "Lead and Partner facing camera",
            }
        )
        if orig_spec is not None
        else None
    )
    aliased_tpl = WorkflowTemplate(
        name="aliased_ref_still",
        graph={"1": {}, "2": {}, "4": {}},
        bindings=WorkflowBindings(
            workflow="aliased_ref_still.json",
            inputs={
                "reference_image": [Binding(node="1", field="image")],
                "set_image": [Binding(node="2", field="image")],
                "reference_image_2": [Binding(node="2", field="image")],
                "reference_image_2_face": [Binding(node="4", field="image")],
            },
        ),
    )
    aliased_pairs = service._preview_bound_reference_pairs(
        project, manifest, manifest.shots[0], aliased_tpl, plate_attached=True
    )
    assert [param for param, _ in aliased_pairs] == [
        "reference_image",
        "reference_image_2",
        "reference_image_2_face",
    ]
