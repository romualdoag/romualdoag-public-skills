# media-dedup DEVLOG

| Loop | Project | Gap | Change | Test |
|---|---|---|---|---|
| D01 | keeper ranking | keeper choice depended on walk order ("first found") and on path length | explicit 10-step rule (reference, pixels, bit depth, camera original, codec class, bitrate/size for same codec, Live Photo, metadata, older date, lexicographic path); per-loser `reason` in plan.json/report; sorted units/groups, `sort_keys` JSON | plugins/media-dedup/tests/test_keeper.py |
| D01b | gatekeeper review | bitrate rule was pairwise (non-transitive) | step 6 is group-level: applied only when all members share a codec; ranking is a plain tuple sort | test_mixed_codec_group_is_order_independent |
