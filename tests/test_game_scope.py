from bench_builder.game_scope import in_intervals, non_game_intervals

CONTRACT = {
    "source_mode": "cinematic",
    "object_catalog": [{"type_id": "env_city"}, {"type_id": "char_lead"}, {"type_id": "ui_logo", "non_game": True},
                       {"type_id": "ui_presents"}, {"type_id": "ui_hud"}],
    "reference_instances": [{"instance_id": "i-logo", "type_id": "ui_logo"}, {"instance_id": "i-city", "type_id": "env_city"}],
    "shot_list": [
        {"id": "shot-01", "start_seconds": 0.0, "end_seconds": 2.0, "subjects": ["ui_logo", "i-logo"],
         "requirement_ids": ["shot-01.cut", "shot-01.text1"]},
        {"id": "shot-02", "start_seconds": 2.0, "end_seconds": 5.0, "subjects": ["env_city", "ui_logo"],
         "requirement_ids": ["shot-02.cut", "shot-02.text1", "shot-02.framing"]},
        {"id": "shot-03", "start_seconds": 5.0, "end_seconds": 7.0, "content": "non_game", "subjects": ["ui_presents"],
         "requirement_ids": ["shot-03.text1"]},
        {"id": "shot-04", "start_seconds": 7.0, "end_seconds": 9.0, "subjects": [], "requirement_ids": ["shot-04.cut"]},
    ],
    "observable_requirements": [
        {"id": "shot-01.cut", "target_type_ids": []},
        {"id": "shot-01.text1", "target_type_ids": ["ui_logo"]},
        {"id": "shot-02.cut", "target_type_ids": ["env_city", "ui_logo"]},
        {"id": "shot-02.text1", "target_type_ids": ["ui_logo"]},
        {"id": "shot-02.framing", "target_type_ids": ["env_city", "ui_logo"], "acceptance": "city with the logo centred"},
        {"id": "shot-03.text1", "target_type_ids": ["ui_presents"]},
        {"id": "shot-04.cut", "target_type_ids": []},
        {"id": "hud.minimap", "target_type_ids": ["ui_hud"]},
        {"id": "logo.glow", "target_type_ids": [], "target_instance_ids": ["i-logo"]},
        {"id": "seq.order", "target_type_ids": [], "acceptance": "shot-01 to shot-04 in order"},
    ],
    "requirement_dependencies": [{"requirement_id": "seq.order", "depends_on": ["shot-01.cut", "shot-02.cut", "shot-04.cut"]},
                                 {"requirement_id": "shot-01.text1", "depends_on": ["shot-01.cut"]}],
    "reference_checkpoints": [{"id": "shot-01"}, {"id": "shot-02"}, {"id": "shot-03"}, {"id": "shot-04"}],
}


def test_non_game_shots_give_the_intervals_reviewers_skip():
    assert non_game_intervals(CONTRACT) == [(0.0, 2.0), (5.0, 7.0)]
    assert in_intervals(1.0, non_game_intervals(CONTRACT)) and not in_intervals(2.0, non_game_intervals(CONTRACT))
