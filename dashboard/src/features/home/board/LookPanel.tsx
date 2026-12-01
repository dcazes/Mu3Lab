import { ImagePlus, Palette, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { type HomeBoardPicture, type HomeWidgetData, postFileApi } from '../../../api';
import { Button } from '../../../components/Button';
import { errorText } from '../../../lib/format';
import { useAppearance } from '../../../lib/theme';
import { GRADIENTS } from '../../../lib/themes';
import { useApi } from '../../../lib/useApi';
import { slideshowKind } from './Backdrop';
import { dataPath } from './boardData';
import type { Board, Look } from './useBoard';

const BACKGROUNDS: [Look['background'], string][] = [
  ['theme', 'Theme'],
  ['none', 'None'],
  ['gradient', 'Gradient'],
  ['picture', 'Picture'],
  ['album', 'Album photo'],
];
const TILES: [Look['tile'], string][] = [
  ['theme', 'Theme'],
  ['filled', 'Filled'],
  ['outlined', 'Outlined'],
  ['frosted', 'Frosted'],
];
// A picture is made this small (longest side) before it is sent: plenty for a screen, quick to load.
const LONGEST = 2400;

/** A picture the person chose, made small enough for a backdrop, as a JPEG. */
async function shrunk(file: File): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, LONGEST / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext('2d')?.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return new Promise((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error('The picture could not be read.'))),
      'image/jpeg',
      0.85,
    ),
  );
}

function Slider({
  label,
  value,
  max,
  hint,
  onChange,
}: {
  label: string;
  value: number;
  max: number;
  hint?: string;
  onChange: (value: number) => void;
}) {
  return (
    <label className="widget-setting look-slider">
      <span className="widget-setting-label">
        {label} <small className="muted">{value}</small>
      </span>
      <input type="range" min={0} max={max} value={value} onChange={(event) => onChange(Number(event.target.value))} />
      {hint && <span className="muted widget-setting-hint">{hint}</span>}
    </label>
  );
}

/** The person's Immich albums, when Immich is installed and their key is set: one is the backdrop. */
function AlbumPicker({
  look,
  slideshow,
  onChange,
}: {
  look: Look;
  slideshow: string;
  onChange: (album: string) => void;
}) {
  const query = encodeURIComponent(JSON.stringify({ source: 'favorites', album_id: '', seconds: 12 }));
  const { data, error } = useApi<HomeWidgetData>(`${dataPath(slideshow)}?settings=${query}`);
  const albums = ((data?.view as { albums?: { id: string; name: string }[] } | undefined)?.albums ?? []).filter(
    (album) => album.id,
  );
  if (error || (data && data.state !== 'ok'))
    return <p className="muted widget-setting-hint">{data?.detail || error || 'The photo app could not be read.'}</p>;
  return (
    <select
      className="widget-input"
      aria-label="Album"
      value={look.album}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">Favourites</option>
      {albums.map((album) => (
        <option key={album.id} value={album.id}>
          {album.name}
        </option>
      ))}
    </select>
  );
}

/**
 * How this board looks (edit mode): what is behind its widgets, how blurred and dimmed that is, and
 * how the widgets sit on it. Every change is one more step to undo, and is saved with Done.
 */
export function LookPanel({ board }: { board: Board }) {
  const [open, setOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const { resolved } = useAppearance();
  // An album photo needs an installed photo app with a slideshow widget.
  const slideshow = slideshowKind(board.kinds);
  const { look, setLook } = board;

  useEffect(() => {
    if (!open) return;
    const away = (event: PointerEvent) => {
      if (!panel.current?.contains(event.target as Node)) setOpen(false);
    };
    const key = (event: KeyboardEvent) => event.key === 'Escape' && setOpen(false);
    document.addEventListener('pointerdown', away, true);
    document.addEventListener('keydown', key);
    return () => {
      document.removeEventListener('pointerdown', away, true);
      document.removeEventListener('keydown', key);
    };
  }, [open]);

  const upload = async (chosen: File | undefined) => {
    if (!chosen) return;
    setSending(true);
    try {
      const result = await postFileApi<HomeBoardPicture>('/api/v1/home/board/pictures', await shrunk(chosen));
      setLook({ background: 'picture', picture: result.picture });
    } catch (cause) {
      toast.error(`The picture was not added: ${errorText(cause)}`);
    } finally {
      setSending(false);
      if (file.current) file.current.value = '';
    }
  };

  const shown = look.background === 'theme' ? (resolved.theme.backdrop ? 'gradient' : 'none') : look.background;
  return (
    <div className="look" ref={panel}>
      <Button variant="ghost" size="sm" icon={Palette} aria-expanded={open} onClick={() => setOpen(!open)}>
        Look
      </Button>
      {open && (
        <section className="look-panel" role="dialog" aria-label="This board's look">
          <header className="board-popover-head">
            <h3>This board’s look</h3>
            <button type="button" className="widget-tool" aria-label="Close" onClick={() => setOpen(false)}>
              <X />
            </button>
          </header>
          <div className="board-popover-body">
            <div className="widget-setting">
              <span className="widget-setting-label">Behind the widgets</span>
              <select
                className="widget-input"
                aria-label="Behind the widgets"
                value={look.background}
                onChange={(event) => setLook({ background: event.target.value as Look['background'] })}
              >
                {BACKGROUNDS.filter(([value]) => value !== 'album' || slideshow).map(([value, label]) => (
                  <option key={value} value={value}>
                    {value === 'theme' ? `${label} (${resolved.theme.name})` : label}
                  </option>
                ))}
              </select>
            </div>
            {look.background === 'gradient' && (
              <div className="look-swatches" role="radiogroup" aria-label="Gradient">
                {GRADIENTS.map((gradient) => (
                  <button
                    key={gradient}
                    type="button"
                    role="radio"
                    aria-checked={look.gradient === gradient}
                    aria-label={gradient}
                    title={gradient[0].toUpperCase() + gradient.slice(1)}
                    className={`look-swatch is-${gradient}`}
                    onClick={() => setLook({ gradient })}
                  />
                ))}
              </div>
            )}
            {look.background === 'picture' && (
              <div className="widget-setting">
                <input
                  ref={file}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  hidden
                  onChange={(event) => void upload(event.target.files?.[0])}
                />
                <Button
                  variant="secondary"
                  size="sm"
                  icon={ImagePlus}
                  loading={sending}
                  onClick={() => file.current?.click()}
                >
                  {look.picture ? 'Choose another picture' : 'Choose a picture'}
                </Button>
                <p className="muted widget-setting-hint">Kept on this server, for your boards only.</p>
              </div>
            )}
            {look.background === 'album' && slideshow && (
              <div className="widget-setting">
                <span className="widget-setting-label">Album</span>
                <AlbumPicker look={look} slideshow={slideshow} onChange={(album) => setLook({ album })} />
                <p className="muted widget-setting-hint">A different photo from it each day, read as you.</p>
              </div>
            )}
            {shown !== 'none' && (
              <>
                <Slider label="Blur" value={look.blur} max={24} onChange={(blur) => setLook({ blur })} />
                <Slider
                  label="Dim"
                  value={look.dim}
                  max={80}
                  hint="Darker keeps the widgets easy to read."
                  onChange={(dim) => setLook({ dim })}
                />
              </>
            )}
            <div className="widget-setting">
              <span className="widget-setting-label">Widgets</span>
              <div className="segmented" role="radiogroup" aria-label="Widgets">
                {TILES.map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={look.tile === value}
                    onClick={() => setLook({ tile: value })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <Slider
              label="See-through"
              value={look.see_through}
              max={70}
              hint="How much of what is behind shows through each widget."
              onChange={(see_through) => setLook({ see_through })}
            />
          </div>
        </section>
      )}
    </div>
  );
}
