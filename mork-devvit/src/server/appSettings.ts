import { settings } from '@devvit/web/server';
import {
  DEFAULT_COTD_CARDS_URL,
  DEFAULT_HELLFALL_API_URL,
  DEFAULT_OFFICIAL_HC_REDDIT_FLAIR,
} from '../shared/constants.js';

/** Devvit CLI may return boolean settings as strings ("true" / "false"). */
export function parseAppBoolean(
  value: boolean | string | undefined,
  defaultValue: boolean,
): boolean {
  if (value === undefined || value === null) {
    return defaultValue;
  }
  if (typeof value === 'boolean') {
    return value;
  }
  const normalized = String(value).trim().toLowerCase();
  if (normalized === 'true' || normalized === '1') {
    return true;
  }
  if (normalized === 'false' || normalized === '0' || normalized === '') {
    return false;
  }
  return defaultValue;
}

export async function getAppBooleanSetting(
  key: string,
  defaultValue: boolean,
): Promise<boolean> {
  const value = await settings.get<boolean | string>(key);
  return parseAppBoolean(value, defaultValue);
}

export async function getOfficialHcRedditFlair(): Promise<string> {
  const value = await settings.get<string>('officialHcRedditFlair');
  const trimmed = value?.trim();
  return trimmed || DEFAULT_OFFICIAL_HC_REDDIT_FLAIR;
}

/** @deprecated COTD uses bundled HC6 JSON; retained for leftover installs. */
export async function getCotdCardsUrl(): Promise<string> {
  const value = await settings.get<string>('cotdCardsUrl');
  const trimmed = value?.trim();
  return trimmed || DEFAULT_COTD_CARDS_URL;
}

/** @deprecated Alias of getCotdCardsUrl for leftover catalogUrl installs. */
export async function getCatalogUrl(): Promise<string> {
  const value = await settings.get<string>('catalogUrl');
  const trimmed = value?.trim();
  return trimmed || (await getCotdCardsUrl());
}

/** @deprecated COTD uses bundled HC6 JSON; retained for existing installs. */
export async function getHellfallApiUrl(): Promise<string> {
  const value = await settings.get<string>('hellfallApiUrl');
  const trimmed = value?.trim();
  return (trimmed || DEFAULT_HELLFALL_API_URL).replace(/\/$/, '');
}
