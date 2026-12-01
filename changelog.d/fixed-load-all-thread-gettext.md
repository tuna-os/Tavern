Fixed a startup crash (`UnboundLocalError` on `_` in the background loader) introduced in 0.1.66 by no longer shadowing the translation function with the stale-flag of cached state reads.
