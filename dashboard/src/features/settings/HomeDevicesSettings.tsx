import { Camera, Pencil, Search, Thermometer, Trash2 } from 'lucide-react';
import { type FormEvent, useEffect, useState } from 'react';
import { toast } from 'sonner';
import {
  api,
  type CameraSettings,
  deleteApi,
  type HomeKitDevices,
  postJsonApi,
  type ThermostatStatus,
} from '../../api';
import { Button } from '../../components/Button';
import { Callout, Card, PageHeader } from '../../components/Layout';
import { PageHelp } from '../../components/PageHelp';
import { Badge } from '../../components/Status';
import { Summary } from '../../components/Viz';
import { errorText } from '../../lib/format';
import { isInstalled } from '../../lib/services';
import { type ApiState, useApi } from '../../lib/useApi';
import { CameraForm, helperBusy, useStreamHelper } from './CameraForm';

/** "21 °C, heating": the thermostat's reading in the unit it shows itself. */
export function thermostatReading(status: ThermostatStatus) {
  if (status.current == null) return '';
  const fahrenheit = status.units === 'fahrenheit';
  const degrees = Math.round(fahrenheit ? status.current * 1.8 + 32 : status.current);
  const doing = status.state === 'heating' ? 'heating' : status.state === 'cooling' ? 'cooling' : 'idle';
  return `${degrees} °${fahrenheit ? 'F' : 'C'}, ${doing}`;
}

/** "just now", "5 min ago", "2 h ago". */
export function ago(then: number, now = Date.now()) {
  const minutes = Math.floor((now - then) / 60_000);
  return minutes < 1 ? 'just now' : minutes < 60 ? `${minutes} min ago` : `${Math.floor(minutes / 60)} h ago`;
}

function ThermostatCard({ status }: { status: ApiState<ThermostatStatus> }) {
  const [found, setFound] = useState<HomeKitDevices['devices'] | null>(null);
  const [searching, setSearching] = useState(false);
  const [picked, setPicked] = useState('');
  const [code, setCode] = useState('');
  const [pairing, setPairing] = useState(false);

  const search = async () => {
    setSearching(true);
    setFound(null);
    try {
      const result = await api<HomeKitDevices>('/api/v1/home/devices/thermostat');
      setFound(result.devices);
      setPicked(result.devices.find((device) => !device.paired)?.id ?? '');
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setSearching(false);
    }
  };
  const pair = async (event: FormEvent) => {
    event.preventDefault();
    setPairing(true);
    try {
      const result = await postJsonApi<ThermostatStatus>('/api/v1/home/devices/thermostat', {
        device_id: picked,
        code,
      });
      toast.success(`${result.name || 'The thermostat'} is paired. Add the Thermostat widget on Home.`);
      setFound(null);
      setCode('');
      await status.reload();
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setPairing(false);
    }
  };
  const remove = async () => {
    try {
      await deleteApi('/api/v1/home/devices/thermostat');
      toast.success('The thermostat was removed from Mu3Lab.');
      await status.reload();
    } catch (cause) {
      toast.error(errorText(cause));
    }
  };

  const paired = status.data?.paired;
  return (
    <Card
      title={
        <span className="device-title">
          <Thermometer aria-hidden /> Thermostat
        </span>
      }
      description="Mu3Lab talks to the thermostat directly on your home network through HomeKit: no cloud account, no Home Assistant. Everyone sees it on Home; administrators change it."
      actions={
        paired ? (
          <Button variant="ghost" size="sm" icon={Trash2} onClick={() => void remove()}>
            Remove
          </Button>
        ) : undefined
      }
    >
      {!status.data && !status.error ? (
        <p className="muted card-loading">Loading…</p>
      ) : paired ? (
        <p>
          <Badge tone="green">Paired</Badge> {status.data?.name}
        </p>
      ) : status.error ? (
        <Callout tone="warning" title="The thermostat did not answer">
          {status.error}
        </Callout>
      ) : (
        <>
          <ol className="device-steps">
            <li>
              On the thermostat, open <b>Menu › Settings › HomeKit</b> (ecobee) to show its 8-digit HomeKit code.
            </li>
            <li>A thermostat can be in one home only: if it is in Apple Home, remove it there first.</li>
            <li>Find it below, type the code and choose Pair.</li>
          </ol>
          <div>
            <Button variant="secondary" icon={Search} loading={searching} onClick={() => void search()}>
              {searching ? 'Looking on your network…' : 'Find thermostats'}
            </Button>
          </div>
          {found && !found.length && (
            <Callout tone="warning" title="No HomeKit thermostat found">
              Check the thermostat is on the same Wi-Fi as this server (not a guest or separate devices network) and
              that its HomeKit code is showing, then look again.
            </Callout>
          )}
          {found && found.length > 0 && (
            <form className="device-form" onSubmit={(event) => void pair(event)}>
              <label className="field">
                <span>Thermostat</span>
                <select value={picked} onChange={(event) => setPicked(event.target.value)} required>
                  {found.map((device) => (
                    <option key={device.id} value={device.id} disabled={device.paired}>
                      {device.name}
                      {device.model ? ` (${device.model})` : ''}
                      {device.paired ? ' — paired elsewhere' : ''}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>HomeKit code</span>
                <input
                  inputMode="numeric"
                  autoComplete="off"
                  placeholder="123-45-678"
                  value={code}
                  onChange={(event) => setCode(event.target.value)}
                  required
                />
              </label>
              <div>
                <Button type="submit" variant="primary" loading={pairing} disabled={!picked}>
                  Pair
                </Button>
              </div>
            </form>
          )}
        </>
      )}
    </Card>
  );
}

interface Shot {
  url: string;
  at: number;
}

function CameraCard({
  settings,
  setShot,
}: {
  settings: ApiState<CameraSettings>;
  setShot: (shot: Shot | null) => void;
}) {
  const helper = useStreamHelper();
  const [testing, setTesting] = useState(false);
  const [editing, setEditing] = useState(false);

  const test = async () => {
    setTesting(true);
    try {
      // The stream helper starts for the picture if it is stopped, so the first one can take a few seconds.
      const response = await fetch(`/api/v1/home/camera/snapshot.jpg?t=${Date.now()}`);
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as { error?: string };
        throw new Error(body.error || 'The camera did not send a picture.');
      }
      setShot({ url: URL.createObjectURL(await response.blob()), at: Date.now() });
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setTesting(false);
    }
  };
  const remove = async () => {
    try {
      await deleteApi('/api/v1/home/devices/camera');
      toast.success('The camera was removed from Mu3Lab.');
      setShot(null);
      setEditing(false);
      await settings.reload();
    } catch (cause) {
      toast.error(errorText(cause));
    }
  };
  const ready = Boolean(helper && isInstalled(helper));
  const configured = Boolean(settings.data?.configured);

  return (
    <Card
      title={
        <span className="device-title">
          <Camera aria-hidden /> Front-door camera
        </span>
      }
      description="A live view on Home for administrators, at home or away. Nothing is recorded; the camera is used only while someone watches. Mu3Lab finds it again if its address changes."
      actions={
        configured ? (
          <Button variant="ghost" size="sm" icon={Trash2} onClick={() => void remove()}>
            Remove
          </Button>
        ) : undefined
      }
    >
      {helperBusy(helper) && (
        <Callout tone="info" title="Getting the live view ready">
          Mu3Lab is installing the small program that plays the camera in a browser. It runs only while someone watches.
        </Callout>
      )}
      {!settings.data && !settings.error ? (
        <p className="muted card-loading">Loading…</p>
      ) : configured && !editing ? (
        <div className="device-actions">
          <Button variant="secondary" loading={testing} disabled={!ready} onClick={() => void test()}>
            Test picture
          </Button>
          <Button variant="secondary" icon={Pencil} onClick={() => setEditing(true)}>
            Edit
          </Button>
        </div>
      ) : (
        <CameraForm
          onSaved={() => {
            setShot(null);
            setEditing(false);
            void settings.reload();
          }}
        >
          {configured && (
            <Button variant="ghost" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          )}
        </CameraForm>
      )}
    </Card>
  );
}

/** One device's status: icon, name, what it is doing now, and a picture when there is one. */
function DeviceStatus({
  icon: Icon,
  name,
  detail,
  picture,
}: {
  icon: typeof Camera;
  name: string;
  detail: string;
  picture?: string;
}) {
  return (
    <li className="you-device">
      {picture ? <img src={picture} alt={`Latest picture from ${name}`} /> : <Icon aria-hidden="true" />}
      <span>
        <b>{name}</b>
        <small>{detail}</small>
      </span>
    </li>
  );
}

/** Settings > Home devices: the thermostat and the front-door camera Home can show. */
export function HomeDevicesSettings() {
  const thermostat = useApi<ThermostatStatus>('/api/v1/home/thermostat');
  const camera = useApi<CameraSettings>('/api/v1/home/devices/camera');
  const helper = useStreamHelper();
  const [shot, setShot] = useState<Shot | null>(null);
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => tick((n) => n + 1), 30_000);
    return () => clearInterval(timer);
  }, []);

  const therm = thermostat.data;
  const reading = therm?.paired ? thermostatReading(therm) : '';
  const configured = Boolean(camera.data?.configured);
  const thermostatLine = therm?.paired
    ? reading
      ? `The thermostat reads ${reading.replace(', ', ' and is ')}`
      : 'The thermostat is paired but has no reading yet'
    : thermostat.error
      ? 'The thermostat did not answer'
      : 'No thermostat is paired yet';
  const cameraLine = configured
    ? helperBusy(helper)
      ? 'the camera’s live view is getting ready'
      : 'the front-door camera is set up'
    : 'no camera is set up';
  const tone =
    thermostat.error || therm?.ok === false || helperBusy(helper)
      ? 'amber'
      : therm?.paired || configured
        ? 'green'
        : 'gray';
  return (
    <>
      <PageHeader
        title="Home devices"
        description="Devices in your home that Mu3Lab can show on the Home page. They stay on your home network."
      />
      {(therm || thermostat.error) && camera.data && (
        <Summary
          tone={tone}
          picture={
            <ul className="you-devices">
              <DeviceStatus
                icon={Thermometer}
                name="Thermostat"
                detail={therm?.paired ? reading || 'Paired, no reading yet' : 'Not paired'}
              />
              <DeviceStatus
                icon={Camera}
                name="Front-door camera"
                detail={
                  !configured
                    ? 'Not set up'
                    : shot
                      ? `Last picture ${ago(shot.at)}`
                      : 'Set up. A picture is taken only when someone watches or you test it.'
                }
                picture={shot?.url}
              />
            </ul>
          }
        >
          {thermostatLine}; {cameraLine}.
        </Summary>
      )}
      <PageHelp>
        <p>
          The thermostat is paired straight over your home network. Everyone sees it on Home; administrators change it.
        </p>
        <p>
          The camera gives administrators a live view on Home. Nothing is recorded: the camera is used only while
          someone watches.
        </p>
        <p>Editing the camera's address or login changes what Home's live view connects to.</p>
      </PageHelp>
      <ThermostatCard status={thermostat} />
      <CameraCard settings={camera} setShot={setShot} />
    </>
  );
}
