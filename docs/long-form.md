# Series and feature editing

Open a short-episode or series project and use **Series collection** to create a show or link that project to an existing show. Each episode has one season/episode slot. The shared bible, character and location descriptions belong to the show and can be edited from any linked episode. New shows inherit the founding episode's bible, character/location descriptions and attached media references. Attach uploaded artwork, voice samples or location recordings to a shared reference to make the source asset available in every linked episode. The episode keeps its own script, media and production notes.

A continuity entry names the originating episode, its project revision and the canon revision current when recorded. Entries remain available after an episode is unlinked. The canon history endpoint (`GET /api/series/{id}/canon/history`) retains each saved version of the bible and shared references.

Use story units to group shots into episodes, acts, sequences or reels. Each unit has an assignee, notes and a lock. Unlock and save a section before editing it. Locking protects the unit's description, assignment, notes, shot membership, relative shot order and shot content. Another section can advance independently.

**Alternate cuts** saves a name against an immutable project revision. For linked episodes the label also records the series canon revision current when the cut was named. Download a cut's edit bundle or render its preview without disturbing the active edit. **Reopen for editing** restores its creative choices as a new project revision and clears its sign-offs. The current assets, usage rights and project budget are retained. Earlier versions and cut labels remain available.

The bundle endpoint accepts `?cut_id=…` or `?version=…`. The render endpoint accepts the same choice as a JSON field. Preview and master runs still apply the delivery checks appropriate to the requested output.
