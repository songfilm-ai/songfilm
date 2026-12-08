# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests verifying Save Inputs endpoints persist video_style."""

from __future__ import annotations


def test_inputs_endpoints_persist_video_style(client) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Style Persistence Song", "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert created.json()["video_style"] == "lipsync"

    # PUT /inputs/text persists narrative style instead of resetting to lipsync.
    res_put = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "Verse one line",
            "music_style": "indie rock",
            "director_guidance": "cinematic night story",
            "video_style": "narrative",
        },
    )
    assert res_put.status_code == 200, res_put.text
    assert res_put.json()["video_style"] == "narrative"

    # PATCH /inputs persists visual style.
    res_patch = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"video_style": "visual"},
    )
    assert res_patch.status_code == 200, res_patch.text
    assert res_patch.json()["video_style"] == "visual"

    # POST /inputs multipart form persists narrative style.
    res_post = client.post(
        f"/api/projects/{pid}/inputs",
        data={
            "lyrics_text": "Updated verse",
            "music_style": "ambient folk",
            "video_style": "narrative",
        },
    )
    assert res_post.status_code == 200, res_post.text
    assert res_post.json()["video_style"] == "narrative"

    # Reload project to confirm persistence in project.yaml.
    fetched = client.get(f"/api/projects/{pid}")
    assert fetched.status_code == 200
    assert fetched.json()["video_style"] == "narrative"
