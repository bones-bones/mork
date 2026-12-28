/** Defaults when subreddit app settings are unset. */
export const DEFAULT_SUBREDDIT = 'HellsCube';

export const DEFAULT_OFFICIAL_HC_REDDIT_FLAIR =
  '5778f0e4-52c0-11eb-9a1d-0ebf18b4acab';

/**
 * @deprecated COTD uses bundled `src/server/data/hc6-unique-prints.json`.
 * Kept so leftover `cotdCardsUrl` / `catalogUrl` settings still resolve.
 */
export const DEFAULT_COTD_CARDS_URL =
  'https://storage.googleapis.com/hellscube-images/cotd/hc6-unique-prints.json';

/** @deprecated Unused; COTD loads the bundled HC6 snapshot. */
export const DEFAULT_CATALOG_URL = DEFAULT_COTD_CARDS_URL;

/** @deprecated COTD no longer calls Hellfall search from Devvit. */
export const DEFAULT_HELLFALL_API_URL = 'https://api.hellfall.skeleton.club';

/** Matches `cogs/Lifecycle.py` card-of-the-day schedule. */
export const COTD_START_DATE = '2025-11-26';
export const COTD_START_INDEX = 726;
export const COTD_HC6_SEARCH_QUERY = 'set:HC6 unique:prints';
export const COTD_CRON = '0 10 * * *';
export const DEFAULT_CARD_OF_THE_DAY_VIA_DEVVIT = true;
