import type { HomeWidgetData } from '../../../api';

// What Mu3Lab's own widgets look like in the Add gallery before they are set up: made-up figures, so
// the gallery asks no service for anything. An app's widgets show the person's own last figures.
const now = () => Date.now() / 1000;
const own = (value: HomeWidgetData['own']): HomeWidgetData =>
  ({
    ok: true,
    state: 'ok',
    detail: '',
    app_id: 'mu3lab',
    app_name: 'Mu3Lab',
    updated_at: now(),
    own: value,
  }) as HomeWidgetData;

const day = (offset: number) => {
  const date = new Date();
  date.setDate(date.getDate() + offset);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
};

/** The settings a sample needs, so the widget draws its figures instead of asking to be set up. */
export const SAMPLE_SETTINGS: Record<string, Record<string, unknown>> = {
  weather: { place: { name: 'Home', latitude: 0, longitude: 0 }, days: 5 },
  stocks: { symbols: ['AAPL', 'MSFT', 'VFV.TO'] },
  rss: { feeds: ['https://example.com/feed'] },
  movers: { still: true },
  bookmarks: {
    links: [
      { name: 'Recipes', url: 'https://example.com' },
      { name: 'School', url: 'https://example.org' },
      { name: 'Bank', url: 'https://example.net' },
    ],
  },
};

const FORECAST = [
  [2, 19, 11, 10],
  [0, 22, 12, 0],
  [61, 16, 10, 80],
  [3, 17, 9, 30],
  [1, 21, 11, 5],
];
const PRICES: [string, string, number, number][] = [
  ['AAPL', 'Apple', 212.4, 1.2],
  ['MSFT', 'Microsoft', 431.1, -0.6],
  ['VFV.TO', 'S&P 500', 148.9, 0.4],
];
const STORIES = ['A bridge opens after ten years', 'Snow on the way this weekend', 'How the library got its garden'];

export const samples = (): Record<string, HomeWidgetData> => ({
  weather: own({
    weather: {
      ok: true,
      units: 'celsius',
      temperature: 18,
      feels_like: 17,
      humidity: 60,
      wind: 12,
      wind_unit: 'km/h',
      code: 2,
      is_day: true,
      days: FORECAST.map(([code, high, low, rain_chance], index) => ({
        date: day(index),
        code,
        high,
        low,
        rain_chance,
      })),
    },
  }),
  stocks: own({
    stocks: {
      ok: true,
      quotes: PRICES.map(([symbol, name, price, change_percent]) => ({
        symbol,
        name,
        price,
        change_percent,
        found: true,
        currency: 'USD',
        points: Array.from(
          { length: 24 },
          (_, at) => price * (1 + (Math.sin(at / 3) + (at * change_percent) / 20) / 90),
        ),
      })),
    },
  }),
  movers: own({
    movers: {
      ok: true,
      movers: PRICES.map(([symbol, name, price, change_percent]) => ({
        symbol,
        name,
        price,
        change_percent,
        currency: 'USD',
      })),
    },
  }),
  rss: own({
    feeds: {
      ok: true,
      feeds: [
        {
          url: 'https://example.com/feed',
          title: 'Local news',
          items: STORIES.map((title, index) => ({
            title,
            url: 'https://example.com',
            published: now() - 3600 * (index * 2 + 1),
          })),
        },
      ],
    },
  }),
});
