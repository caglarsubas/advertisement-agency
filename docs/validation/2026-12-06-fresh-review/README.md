# Fresh physical realism review of 144 clips

The reviewer matched 73 of 78 documented primary failures, up from 35. It recovered 40 previous misses, retained 33 previous catches and lost two. Five remain unresolved. The gain came entirely from identifying missing or incorrect requested actions. Direct detection of the three documented physical contradictions fell from two to zero.

Every original MP4 ran through the same frozen production reviewer on 5–6 December 2026. The local run took 4 h 36 min 46 s and produced 144 fresh receipts covering 11,520 displayed frames and 1,440 eight-frame windows. The source bytes, raster and presentation timeline matched the preceding comparison for every clip. All windows produced valid responses. A valid response can still express uncertainty or give a wrong diagnosis.

## What changed

The local window review checks object movement against fixed scene features and bounds citations to displayed frames. A separate observer describes the opening, middle and ending without seeing the prompt. The comparison then reads the requested shot and inspects an overview of up to 80 frames and nine larger detail frames. A localized appearance check measures disappearing foreground contrast, then asks the vision model to inspect four adjacent frames before declaring an object-continuity fault. The original native hand-and-cup stage also ran on the café handoff.

Of the previous 43 misses, the reviewer recovered all 21 where the camera left out a subject or interaction, all 11 incomplete reveals, crossings, releases or cuts, and eight of ten unchanged target states. It still missed the single previously documented loss of object opacity. Recovery required an independently matched formal finding with a specific visible failure and frame evidence. Merely marking the clip as missing earned no credit.

## Results by family

| Failure family | Documented | Previous matches | Fresh matches | Remaining |
|---|---:|---:|---:|---:|
| Static geometry and support | 0 | 0 | 0 | 0 |
| Identity and object permanence | 12 | 7 | 12 | 0 |
| Rigidity and scale | 12 | 4 | 10 | 2 |
| Kinematics | 5 | 2 | 4 | 1 |
| Dynamics and stability | 2 | 1 | 2 | 0 |
| Contact and collision | 5 | 3 | 4 | 1 |
| Human articulation | 11 | 4 | 11 | 0 |
| Cloth and deformation | 8 | 1 | 8 | 0 |
| Fluids and granular materials | 8 | 5 | 7 | 1 |
| Optics and lighting | 4 | 2 | 4 | 0 |
| Causality and state transitions | 6 | 3 | 6 | 0 |
| Time and cross-shot continuity | 5 | 3 | 5 | 0 |

Missing or wrong action improved from 33/75 to 73/75. Human articulation rose from 4/11 to 11/11, including the absent two-foot transfer. Direct contradictions went from 2/3 to 0/3. The original development split improved from 7/12 to 11/12 and the original holdout split from 28/66 to 62/66. We inspected this cohort when developing the changes. These are paired results on previously seen clips, scored against the frozen AI-assisted visual audit.

![Original frames for recovered findings, persistent misses, a regression and a false rejection](changed-decisive-frames.jpg)

## Five unresolved primary failures

| Clip | Change | What the reviewer missed |
|---|---|---|
| Clock hand | Still missed | The red pointer holds its angle against the same dial marks. |
| Ruler | Still missed | The ruler bands stay aligned with the grid. Blur was read as rotation. |
| Bowling pin | Still missed | The left ball takes on the lane color before contact. The crop detector found F19–22. The verifier described translucency but withheld a finding because it could not rule out an occluder. |
| Domino | Previous catch lost | The rigid tile's edge bends. The fresh review missed that specific deformation. |
| Rice pile | Previous catch lost | A solid cylinder appears beside the scoop around F16–18 and is gone by F23. The review reported the missing pour and missed the transient cylinder. |

## Specificity and chronology

The family comparison labelled 134 of 144 shots missing, six supported and four unverified. Of 64 reference-unclear clips, 59 received a missing verdict. The evidence gives no population false-positive rate for that group. On a preselected subset of ten, three decisive explanations were grounded, four contradicted the original frames and three lacked sufficient evidence. Both known cue-supported clips received a whole-shot missing verdict. Only the tripod verdict directly rejected the supported physical cue. The hammock review recognized the sag and ground clearance while disputing other shot requirements.

A text audit found that 96 of 144 comparison explanations reached the 450-character schema limit and 90 ended mid-thought, including 86 at the limit. The separate verdict stage reads those explanations. The effect of the clipped text on any individual verdict remains unmeasured.

Four additional filmed controls tested a sequence and its reversal with the same frames. Three of four status labels were right. Only one had both the correct label and the required time-ordered evidence. In one false rejection the reviewer treated the hand still holding a cup in the middle of the shot as a release failure even though the hand withdrew later. These controls are outside the 144-clip count.

The 14 opacity proposals across 12 clips produced zero formal opacity findings. Single-frame localization, the correct object identity, the critical transition and an independent positive control should all be checked before using a physical verdict to authorize an automatic retake. The next detector priority is object-relative motion and shape tracking through short transitions, tested against genuine unchanged orientation, physical deformation and ordinary occlusion.

[144 paired case decisions with source and receipt hashes](paired-scenarios.csv) · [Run the fresh reviewer](../../local-realism-baseline.md#fresh-review-across-failure-families)

The full local study is in `data/realism-experiments/2026-12-05-fresh-family-review/`. Its `index.html` links the original clips, frame-level decisions, specificity sample and separate filmed controls. The fresh run proof is in `data/realism-rescore/2026-12-05-fresh-families/fresh-run-proof.json`. The frozen run manifest SHA-256 is `56902807f4a60c4f667800e6b11e9b908d6c77866d4979358dcbb3beab74be71`.
