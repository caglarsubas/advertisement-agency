# Native-frame cup handoff review, 5 December 2026

The tracked transfer reviewer recognized the filmed handoff, localized the missing grip formation in the previously rejected realistic generation, and recorded the missing visible transfer in the baseline café shot. These three clips served as development controls. The scorecard uses the previously frozen AI-assisted visual audit.

| Control | Source SHA-256 prefix | Native frames | Frames with cup and both working hands localized | Decision and cited evidence |
|---|---|---:|---:|---|
| Filmed performance | `dd08819d08e2` | 124 | 102 | Supported. Receiver approaches at F46, establishes visible grip at F58, giver changes from shared contact at F80 to a visible gap at F82, and the receiver carries the cup at F89. |
| Previously rejected realistic generation | `08754b6e2c82` | 85 | 63 | Contradicted. The receiver starts against the cup with a narrow thumb–index opening. It remains compact in 56 of the first 65 frames. The giver changes from contact at F36 to separation at F39. The receiver and cup move together at F60–64 without a visible opening and wrap. |
| Baseline café generation | `7176338e58f6` | 80 | 0 | Missing action. No shared cup trajectory was found. Separate full-frame observations from the beginning, middle and end showed at most one working hand. The localized finding cites F12, F39 and F66. |

The cup and receiver were localized in all 85 frames of the realistic generation. The giver's working hand was localized in 63. In the filmed clip the cup was localized in 110 frames, the giver's hand in 116 and the receiver's hand in 124. A hand localization may use a body-associated wrist and coarse fingertips. The grip test requires finer hand geometry. The release frame numbers bracket observable separation. Hidden contacts, individual finger anatomy and support forces remain unresolved by a single view.

A frozen contact frame repeated for 30 frames received an unverified verdict. A horizontally mirrored rendition of the filmed performance also received an unverified verdict. The original control result therefore has limited evidence of camera-view robustness. Editorial acceptance remains a separate decision.

## Paired rescore

All 144 original videos and their earlier review receipts were checked. Only the development café brief requested a two-person cup handoff. It received a fresh tracker pass across all 80 frames. The other 143 retained their previous whole-shot and window findings.

| Primary issue coverage | Previously caught | Now caught |
|---|---:|---:|
| All documented failures | 34/78 | 35/78 |
| Human articulation | 3/11 | 4/11 |
| Development failures | 6/12 | 7/12 |
| Held-out failures | 28/66 | 28/66 |

43 documented primary failures remain without matching findings, including the six earlier outright misses. The sole recovered diagnosis was the missing two-person transfer. It previously had a withheld verdict.

The local study directory is `data/realism-experiments/2026-12-05-handoff-tracks/`. It contains the source-verified qualification, per-frame trajectories, original and overlaid frames, and the paired scorecard. The per-case rescore receipts are in `data/realism-rescore/2026-12-05-tracked-handoffs/`. [Running the native-frame reviewer](../local-realism-baseline.md#track-hands-and-cups-on-native-frames)
