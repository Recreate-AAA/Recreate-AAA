from collections import Counter

from PIL import Image

from bench_builder import video_agent_inventory as inventory


def test_inventory_reuses_only_request_local_source_metadata(tmp_path, monkeypatch):
    samples, analysis = tmp_path / 'samples', tmp_path / 'analysis'
    image_path = samples / 'clip/frame.png'
    image_path.parent.mkdir(parents=True)
    Image.new('RGB', (16, 12), 'red').save(image_path)
    relative = image_path.relative_to(tmp_path).as_posix()
    manifest_path = image_path.parent / 'frames.json'
    inventory._save(manifest_path, {'video': 'v1', 'frames': [
        {'path': relative, 'timestamp_seconds': 1},
        {'path': relative, 'timestamp_seconds': 99},
    ]})
    inventory._save(analysis / 'game_design.json', {'evidence': [
        {'id': f'e{i}', 'frame_path': relative, 'video_id': 'v1',
         'timestamp_seconds': 1, 'image_size': [16, 12]} for i in range(40)
    ], 'input_timeline': {'controls': {'jump': 'Space'}, 'mouse_deg_per_px': 0.1,
                          'control': [{'start': 0.0, 'end': 1.0, 'camera': 'none'}],
                          'actions': [{'t': 0.5, 'action': 'jump'}]}})
    monkeypatch.setattr(inventory, '_status', lambda *_: {'ready': True, 'pending': [], 'counts': {}})
    monkeypatch.setattr(inventory, 'validate_requirement_taxonomy', lambda *a, **k: [])
    counts = Counter()
    original_read, original_open = inventory._read, Image.open

    def read(path):
        counts[path] += 1
        return original_read(path)

    def open_image(path, *args, **kwargs):
        counts['images'] += 1
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(inventory, '_read', read)
    monkeypatch.setattr(Image, 'open', open_image)
    assert inventory.inventory_status(samples, analysis)['ready']
    assert counts[manifest_path] == counts['images'] == 1

    # A later poll must re-read changed source dimensions and manifest metadata.
    Image.new('RGB', (20, 12), 'blue').save(image_path)
    inventory._save(manifest_path, {'video': 'changed', 'frames': []})
    status = inventory.inventory_status(samples, analysis)
    assert len(status['pending']) == 80
    assert counts[manifest_path] == counts['images'] == 2


