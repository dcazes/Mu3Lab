import type { CSSProperties } from 'react';
import type { HomeWidgetData, HomeWidgetKind } from '../../../api';
import { useApi } from '../../../lib/useApi';
import type { Theme } from '../../../lib/themes';
import { dataPath } from './boardData';
import type { Look } from './useBoard';

/** Today, as a count of days: which of an album's photos is today's. */
const dayNumber = () => {
  const today = new Date();
  return Math.floor(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()) / 86_400_000);
};

/** The board kind of a photo app's slideshow widget, when an installed app offers one. */
export const slideshowKind = (kinds: readonly HomeWidgetKind[]) =>
  kinds.find((kind) => kind.view === 'slideshow')?.kind;

/** The photos an album (or the person's favourites) holds in a photo app, read as the viewer, for one each day. */
function useAlbumPhoto(look: Look, slideshow: string | undefined) {
  const settings = { source: look.album ? 'album' : 'favorites', album_id: look.album, seconds: 12 };
  const query = encodeURIComponent(JSON.stringify(settings));
  const { data } = useApi<HomeWidgetData>(
    look.background === 'album' && slideshow ? `${dataPath(slideshow)}?settings=${query}` : null,
  );
  const slides = ((data?.view as { slides?: { id: string }[] } | undefined)?.slides ?? []).filter((slide) => slide.id);
  if (!slides.length || !slideshow) return '';
  // The same photo all day, a new one tomorrow.
  const day = dayNumber();
  const slide = slides[day % slides.length];
  return `/api/v1/home/widgets/${encodeURIComponent(slideshow)}/file/${slide.id}?settings=${query}`;
}

/**
 * What the board shows behind its widgets: the theme's backdrop, a gradient, a picture the person
 * uploaded, or today's photo from an album in a photo app. It fills the page behind Home, blurred and dimmed
 * as the board's look says, and draws nothing at all for a plain board.
 */
export function Backdrop({ look, theme, slideshow }: { look: Look; theme: Theme; slideshow?: string }) {
  const photo = useAlbumPhoto(look, slideshow);
  let image = '';
  let gradient = '';
  if (look.background === 'theme' && theme.backdrop) gradient = theme.backdrop;
  else if (look.background === 'gradient') gradient = look.gradient;
  else if (look.background === 'picture' && look.picture)
    image = `/api/v1/home/board/pictures/${encodeURIComponent(look.picture)}`;
  else if (look.background === 'album') image = photo;
  if (!image && !gradient) return null;
  const style = {
    '--backdrop-blur': `${look.blur}px`,
    '--backdrop-dim': String(look.dim / 100),
    ...(image ? { backgroundImage: `url("${image}")` } : {}),
  } as CSSProperties;
  return (
    <div className="board-backdrop" aria-hidden>
      <div className={`board-backdrop-image${gradient ? ` is-${gradient}` : ''}`} style={style} />
      <div className="board-backdrop-dim" style={style} />
    </div>
  );
}
