import type { CSSProperties } from 'react';
import type { HomeWidgetData } from '../../../api';
import { useApi } from '../../../lib/useApi';
import type { Theme } from '../../../lib/themes';
import { dataPath } from './boardData';
import type { Look } from './useBoard';

const SLIDESHOW = 'immich:slideshow';

/** Today, as a count of days: which of an album's photos is today's. */
const dayNumber = () => {
  const today = new Date();
  return Math.floor(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()) / 86_400_000);
};

/** The photos an Immich album (or the person's favourites) holds, read as the viewer, for one each day. */
function useAlbumPhoto(look: Look) {
  const settings = { source: look.album ? 'album' : 'favorites', album_id: look.album, seconds: 12 };
  const query = encodeURIComponent(JSON.stringify(settings));
  const { data } = useApi<HomeWidgetData>(
    look.background === 'immich' ? `${dataPath(SLIDESHOW)}?settings=${query}` : null,
  );
  const slides = ((data?.view as { slides?: { id: string }[] } | undefined)?.slides ?? []).filter((slide) => slide.id);
  if (!slides.length) return '';
  // The same photo all day, a new one tomorrow.
  const day = dayNumber();
  const slide = slides[day % slides.length];
  return `/api/v1/home/widgets/${encodeURIComponent(SLIDESHOW)}/file/${slide.id}?settings=${query}`;
}

/**
 * What the board shows behind its widgets: the theme's backdrop, a gradient, a picture the person
 * uploaded, or today's photo from an Immich album. It fills the page behind Home, blurred and dimmed
 * as the board's look says, and draws nothing at all for a plain board.
 */
export function Backdrop({ look, theme }: { look: Look; theme: Theme }) {
  const photo = useAlbumPhoto(look);
  let image = '';
  let gradient = '';
  if (look.background === 'theme' && theme.backdrop) gradient = theme.backdrop;
  else if (look.background === 'gradient') gradient = look.gradient;
  else if (look.background === 'picture' && look.picture)
    image = `/api/v1/home/board/pictures/${encodeURIComponent(look.picture)}`;
  else if (look.background === 'immich') image = photo;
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
