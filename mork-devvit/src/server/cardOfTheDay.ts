import { redis } from '@devvit/web/server';
import type { CatalogCard } from '../shared/catalog.js';
import {
  COTD_START_DATE,
  COTD_START_INDEX,
  DEFAULT_CARD_OF_THE_DAY_VIA_DEVVIT,
  DEFAULT_SUBREDDIT,
} from '../shared/constants.js';
import { getAppBooleanSetting, getOfficialHcRedditFlair } from './appSettings.js';
import hc6UniquePrints from './data/hc6-unique-prints.json';
import { submitImagePost } from './postCard.js';

const LAST_RUN_KEY = 'cotd:lastDate';

export type CardOfTheDayResult = {
  skipped: boolean;
  reason?: string;
  cardName?: string;
  postId?: string;
  permalink?: string;
};

type HellfallSearchResponse = {
  object?: string;
  total_cards?: number;
  data?: CatalogCard[];
};

function utcDateString(): string {
  return new Date().toISOString().slice(0, 10);
}

function daysSinceStart(startDate: string): number {
  const [year, month, day] = startDate.split('-').map(Number);
  const now = new Date();
  const todayUtc = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const startUtc = Date.UTC(year, month - 1, day);
  return Math.floor((todayUtc - startUtc) / (24 * 60 * 60 * 1000));
}

/**
 * Load HC6 unique-prints list for COTD from the bundled snapshot.
 * Hellfall search JSON shape `{ data: [...] }` or a bare array are both accepted.
 */
export function loadHc6Cards(
  payload: HellfallSearchResponse | CatalogCard[] = hc6UniquePrints as HellfallSearchResponse,
): CatalogCard[] {
  if (Array.isArray(payload)) {
    return payload;
  }
  if (!Array.isArray(payload.data)) {
    throw new Error('cotd cards missing data array');
  }
  return payload.data;
}

export function pickCardOfTheDay(cards: CatalogCard[]): CatalogCard | null {
  const offset = COTD_START_INDEX - daysSinceStart(COTD_START_DATE);
  if (offset < 0 || offset >= cards.length) {
    return null;
  }
  return cards[offset];
}

export async function runCardOfTheDay(): Promise<CardOfTheDayResult> {
  const viaDevvit = await getAppBooleanSetting(
    'cardOfTheDayViaDevvit',
    DEFAULT_CARD_OF_THE_DAY_VIA_DEVVIT,
  );
  if (!viaDevvit) {
    return { skipped: true, reason: 'devvit_disabled' };
  }

  const today = utcDateString();
  const lastRun = await redis.get(LAST_RUN_KEY);
  if (lastRun === today) {
    return { skipped: true, reason: 'already_ran_today' };
  }

  const flairId = await getOfficialHcRedditFlair();
  const hc6Cards = loadHc6Cards();
  const card = pickCardOfTheDay(hc6Cards);
  if (!card) {
    return { skipped: true, reason: 'no_card_for_today' };
  }

  const name = card.name?.trim();
  const imageUrl = card.image?.trim();
  if (!name || !imageUrl || !/^https:\/\//i.test(imageUrl)) {
    throw new Error(
      `invalid catalog card: name=${name ?? ''}, image=${imageUrl ?? ''}`,
    );
  }

  const post = await submitImagePost({
    title: `HC6 Card of the day: ${name}`,
    imageUrl,
    flairId,
    subredditName: DEFAULT_SUBREDDIT,
  });

  await redis.set(LAST_RUN_KEY, today);

  return {
    skipped: false,
    cardName: name,
    postId: post.postId,
    permalink: post.permalink,
  };
}
