// Set NEXT_PUBLIC_API_URL to override. An empty value falls back to these defaults.
const DEFAULT_API = process.env.NODE_ENV === "production" ? "https://verrier-x-api.onrender.com" : "http://localhost:8000";
export const API_URL = (process.env.NEXT_PUBLIC_API_URL || DEFAULT_API).replace(/\/$/, "");

export type Mode = "seasons" | "difference" | "exposures" | "tracked";
/** Motion of the object to follow in the "tracked" view: mas/yr (east, north) and parallax in mas. */
export type Motion = { pm_ra: number; pm_dec: number; parallax: number };
export type Query = { ra: number; dec: number; fov: number; band: number; mode: Mode; motion?: Motion };

export const hasMotion = (m?: Motion): m is Motion => !!m && (m.pm_ra !== 0 || m.pm_dec !== 0 || m.parallax !== 0);

/** The page address for a query, so that a link opens the same view. */
export function queryUrl(q: Query): string {
  let url = `?ra=${q.ra}&dec=${q.dec}&fov=${q.fov}&band=${q.band}&mode=${q.mode}`;
  if (hasMotion(q.motion)) url += `&pm_ra=${q.motion.pm_ra}&pm_dec=${q.motion.pm_dec}&parallax=${q.motion.parallax}`;
  return url;
}

export type Frame = {
  index: number;
  id: string;
  time: string;
  mjd: number;
  season: number;
  detector: number;
  wavelength_um: number | null;
  bandwidth_um: number | null;
  wavelength_min_um?: number | null;
  wavelength_max_um?: number | null;
  time_start?: string;
  time_end?: string;
  n_exposures: number;
  minus?: { season: number; time_start: string; time_end: string; n_exposures: number };
  all_visits?: boolean;
  coverage: number;
  bad_fraction: number;
  saturated_pixels: number;
  target_flags: string[];
  flag_fractions?: Record<string, number>;
  collection: string;
  png_url: string;
  source_url: string;
};

export type Season = { index: number; start: string; end: string; frames: number };

export type Result = {
  status: "done";
  key: string;
  request: { ra: number; dec: number; fov_arcmin: number; band: number; mode: Mode };
  grid: { size_px: number; scale_arcsec: number };
  track?: (Motion & { epoch: number; moved_arcsec: number; sky_removed: boolean }) | null;
  exposures_per_detector: Record<string, number>;
  exposures_in_band: number;
  seasons: Season[];
  frames: Frame[];
  warnings: string[];
  complete: boolean;
};

export type Working = { status: "working"; stage: string; done: number; total: number; message: string };
export type Failed = { status: "error"; message: string };

/** Detector number -> wavelength range in microns. */
export const DETECTORS: { id: number; range: string }[] = [
  { id: 1, range: "0.75–1.10" },
  { id: 2, range: "1.10–1.62" },
  { id: 3, range: "1.62–2.42" },
  { id: 4, range: "2.42–3.82" },
  { id: 5, range: "3.82–4.42" },
  { id: 6, range: "4.42–5.00" },
];

export async function getFrames(q: Query, signal: AbortSignal): Promise<Result | Working | Failed> {
  const params = new URLSearchParams({ ra: String(q.ra), dec: String(q.dec), fov: String(q.fov), band: String(q.band), mode: q.mode });
  if (q.mode === "tracked" && q.motion) {
    params.set("pm_ra", String(q.motion.pm_ra));
    params.set("pm_dec", String(q.motion.pm_dec));
    params.set("parallax", String(q.motion.parallax));
  }
  const res = await fetch(`${API_URL}/api/frames?${params}`, { signal });
  if (res.status === 422) return { status: "error", message: "Those coordinates or settings are out of range." };
  if (!res.ok) return { status: "error", message: `The server answered with an error (${res.status}).` };
  return res.json();
}

export type GaiaStar = { id: string; ra: number; dec: number; pmra: number; pmdec: number; parallax: number | null; g: number | null };

/** Gaia DR3 stars around a position (2016.0 positions, proper motions in mas/yr). Empty if unavailable. */
export async function getGaia(ra: number, dec: number, fov: number, signal: AbortSignal): Promise<GaiaStar[] | null> {
  try {
    const res = await fetch(`${API_URL}/api/gaia?ra=${ra}&dec=${dec}&fov=${fov}`, { signal });
    if (!res.ok) return null;
    return (await res.json()).stars as GaiaStar[];
  } catch {
    return null;
  }
}

export type CatwiseSource = { id: string; ra: number; dec: number; pmra: number; pmdec: number; w1: number | null; w2: number | null };
export type Catwise = { epoch: number; sources: CatwiseSource[] };

/** CatWISE2020 infrared sources around a position (2015.405 positions, motions in mas/yr). Null if unavailable. */
export async function getCatwise(ra: number, dec: number, fov: number, signal: AbortSignal): Promise<Catwise | null> {
  try {
    const res = await fetch(`${API_URL}/api/catwise?ra=${ra}&dec=${dec}&fov=${fov}`, { signal });
    if (!res.ok) return null;
    const body = await res.json();
    return { epoch: body.epoch, sources: body.sources };
  } catch {
    return null;
  }
}

const RAD = Math.PI / 180;

/** The MJD of a decimal year, for moving catalogue positions to a common date. */
export function mjdOfYear(year: number): number {
  return 51544.5 + (year - 2000) * 365.25;
}

type Moving = { ra: number; dec: number; pmra: number; pmdec: number };

/**
 * Where a catalogue source is at a given date, as offsets in arcseconds (east, north) from the
 * field centre. `epoch` is the decimal year of the catalogue position: 2016.0 for Gaia DR3,
 * 2015.405 for CatWISE2020. Motions are in mas/yr with cos(dec) already applied to RA.
 */
export function starOffset(star: Moving, mjd: number, ra0: number, dec0: number, epoch = 2016.0): [number, number] {
  const years = 2000 + (mjd - 51544.5) / 365.25 - epoch;
  const dec = star.dec + (star.pmdec * years) / 3.6e6;
  const ra = star.ra + (star.pmra * years) / 3.6e6 / Math.cos(star.dec * RAD);
  const da = (ra - ra0) * RAD, d = dec * RAD, d0 = dec0 * RAD;
  const denom = Math.sin(d0) * Math.sin(d) + Math.cos(d0) * Math.cos(d) * Math.cos(da);
  const xi = (Math.cos(d) * Math.sin(da)) / denom;
  const eta = (Math.cos(d0) * Math.sin(d) - Math.sin(d0) * Math.cos(d) * Math.cos(da)) / denom;
  return [(xi / RAD) * 3600, (eta / RAD) * 3600];
}

export type Resolved = { name: string; ra: number; dec: number; moved_arcsec: number; epoch: number; pm_ra: number; pm_dec: number; parallax?: number };

/** Look up an object name. Returns the position, or a message saying why not. */
export async function resolveName(name: string): Promise<Resolved | string> {
  try {
    const res = await fetch(`${API_URL}/api/resolve?name=${encodeURIComponent(name)}`);
    if (res.status === 404) return `No object called "${name}" was found. Check the spelling, or enter coordinates.`;
    if (!res.ok) return "The name lookup service could not be reached. Enter coordinates instead.";
    return res.json();
  } catch {
    return "The VERRIER-X server could not be reached.";
  }
}

/** What each SPHEREx quality flag means, in plain words. */
export const FLAG_MEANING: Record<string, string> = {
  SOURCE: "a known star or galaxy (not a problem)",
  TRANSIENT: "sudden jump during the exposure, usually a cosmic-ray hit",
  OVERFLOW: "too bright for the detector",
  NONLINEAR: "bright enough that the response is unreliable",
  SUR_ERROR: "the signal ramp could not be fitted",
  NONFUNC: "dead pixel",
  HOT: "pixel with high dark current",
  COLD: "pixel with low response",
  DICHROIC: "low sensitivity at the edge of the band",
  MISSING_DATA: "no data received",
  FULLSAMPLE: "pixel read out in full for calibration",
  PHANMISS: "reference correction missing",
  PERSIST: "afterglow from an earlier bright exposure",
  OUTLIER: "value disagrees with other exposures",
  CROSSTALK: "electrical echo of a bright star",
  GHOST: "optical reflection of a bright star",
  GHOST_FPA: "reflection off the detector",
  GHOST_EXT: "reflection from outside the field",
  STREAK: "satellite trail",
  BLOOM: "charge spilled from a saturated star",
  SNOWBALL: "large cosmic-ray hit",
  HALO: "ring around a cosmic-ray hit or trail",
};
