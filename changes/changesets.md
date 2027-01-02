minor: gdd, gdd-pr-land
Pull requests add a `changes/` fragment instead of bumping versions and revisions; a manually started release does the bumps through a release pull request. `gdd-pr-land` removes `restack.py` and its `GDD_BASE_BRANCH`, `GDD_GENERATORS`, `GDD_SHIPPED_PATHS` and `GDD_UNION_PATHS` settings for restack.
