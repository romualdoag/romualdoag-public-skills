# media-dedup DEVLOG

| Loop | Project | Gap | Change | Test |
|---|---|---|---|---|
| D01 | keeper ranking | keeper choice depended on walk order ("first found") and on path length | explicit 10-step rule (reference, pixels, bit depth, camera original, codec class, bitrate/size for same codec, Live Photo, metadata, older date, lexicographic path); per-loser `reason` in plan.json/report; sorted units/groups, `sort_keys` JSON | plugins/media-dedup/tests/test_keeper.py |
