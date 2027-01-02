minor: gdd, gdd-pr-land
Pull requests add a `changes/` fragment instead of bumping versions and revisions; a release workflow does the bumps after CI passes on `main`. `gdd-pr-land` removes `restack.py` and its `GDD_BASE_BRANCH`, `GDD_GENERATORS`, `GDD_SHIPPED_PATHS` and `GDD_UNION_PATHS` settings for restack.
