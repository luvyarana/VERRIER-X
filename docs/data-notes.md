# Data notes

Results of the two data checks (V01 coverage, V02 cutouts), run on 2026-11-14.
Scripts: `scripts/v01_coverage_spike.py`, `scripts/v02_cutout_spike.py`. Raw coverage output: `docs/coverage.json`.

## 1. Which collections to search

| Collection | Dates covered | Use |
|---|---|---|
| `spherex_dr1`, `spherex_dr1_deep` | April 2025 → May 2026 | **Yes.** Data Release 1, reprocessed (file version `l2b-v27`). |
| `spherex_qr3`, `spherex_qr3_deep` | May 2026 → October 2026 | **Yes.** Newest data, same file version. |
| `spherex_qr2`, `spherex_qr2_deep` | April 2025 → July 2026 on S3 | **No.** Older processing; its search returned nothing for the test targets. DR1 replaces it. |

DR1 is not mentioned in the IRSA documentation dated September 2026. It was found by listing the S3 bucket, which also holds an all-sky map at `dr1/hips5_cube/hips_20261026/`.

The "deep" collections cover only the survey's deep fields near the ecliptic poles. R Draconis is in one.

## 2. Coverage of the five test targets

Search radius 0.02°. A season is a run of exposures with no gap longer than 30 days.

| Target | Seasons (number of files) | Total |
|---|---|---|
| Barnard's Star | Aug–Oct 2025 (120), Mar–May 2026 (122), Aug–Sep 2026 (124) | 366 |
| Epsilon Indi B | Apr–Jun 2025 (128), Sep–Nov 2025 (147), Apr–May 2026 (76), Sep–Oct 2026 (120) | 471 |
| WISE 0855 | May 2025 (30), Oct–Dec 2025 (128), Apr–May 2026 (100) | 258 |
| RW Aurigae | Sep 2025 (113), Feb–Mar 2026 (114), Sep 2026 (111) | 338 |
| R Draconis (wide) | May–Jul 2025 (165), Oct 2025–Jan 2026 (214), Apr–May 2026 (48), May–Jul 2026 (127) | 554 |
| R Draconis (deep) | Apr–May 2025 (87), Aug–Nov 2025 (261), Feb–May 2026 (892), Jul–Sep 2026 (738) | 1,978 |

Every target has at least three seasons, so motion and variability can be shown for all five. R Draconis has far more data than the others, so requests need a cap on the number of exposures.

## 3. How to get the pixels

**Chosen route: read directly from the Amazon S3 mirror with byte-range requests.**

- Bucket: `nasa-irsa-spherex` (region `us-east-1`), public, no login.
- An IRSA access URL becomes an S3 URL by swapping the prefix `https://irsa.ipac.caltech.edu/ibe/data/spherex/` for `https://nasa-irsa-spherex.s3.us-east-1.amazonaws.com/`.
- The reader fetches each extension's header and then only the rows that contain the cutout. A 10-arcminute cutout needs about 1 MB per extension, not the whole 60–70 MB file.
- Checked: pixels are identical to a full local copy of the file (IMAGE, FLAGS, VARIANCE, ZODI), and the compressed FLAGS path matches astropy's own decoding.

**Why not the IRSA cutout service:** it works, but IRSA returned 502 and 503 errors repeatedly on 14 November, on the cutout service, the image search (SIA) and the table search (TAP). S3 never failed.

**Why not astropy's built-in remote reading:** it took 11–37 seconds per extension, because it reads row by row.

**Speed** (measured from a laptop in India to `us-east-1`):

| Test | Time |
|---|---|
| One 10-arcminute cutout, four extensions | 8–19 s |
| 8 cutouts at once | about 3.3 s each |
| 16 cutouts at once | about 2.3 s each |

Most of this is network distance. A backend hosted in the eastern US should be much faster; this must be re-measured after deployment.

**The search still depends on IRSA.** There is no footprint index on S3. Search results must be cached on disk, and the five test targets must be pre-fetched before judging.

## 4. Two file layouts

| Extension | QR2 (`l2b-v20`) | DR1 and QR3 (`l2b-v27`) |
|---|---|---|
| IMAGE | plain image | plain image |
| FLAGS | plain image | **Rice-compressed table**, one image row per table row |
| VARIANCE | plain image | plain image |
| ZODI | plain image | plain image |
| PSF | cube, 101×101×121 | replaced by **EPSF** table |
| WCS-WAVE | table | table |
| File size | about 71.6 MB | about 62 MB |

The reader finds extensions by name and handles both layouts.

## 5. End-to-end proof: Barnard's Star moves

Six detector-2 exposures per season, 17-pixel cutouts, rough brightness-weighted position of the star.

| Season | Offset east | Offset north |
|---|---|---|
| August 2025 | −5.5″ | −4.1″ |
| March 2026 | −8.2″ | +0.9″ |
| August 2026 | −9.8″ | +6.1″ |

- August 2025 → March 2026: 5.1″ north in 0.56 years, about 10.3″/yr.
- March 2026 → August 2026: 5.2″ north in 0.43 years, about 12.6″/yr.
- Catalogue value: about 10.4″/yr, northward.

The total over one year is 10.2″ north, or about 1.7 pixels. The measurement is rough: scatter between exposures is 1–3″, and the star's core has 4–5 blank (NaN) pixels in every exposure, probably from saturation. The east–west wobble is consistent in size with the star's parallax but was not modelled.

## 6. Things the tool must handle

- **Bright stars have blank cores.** Barnard's Star has NaN pixels at its centre. The display must not show these as black holes.
- **Flag bit 21 ("known source") is set on 96–100% of pixels near Barnard's Star.** That field is crowded. Bit 21 must never be treated as "bad".
- **Positions change.** Search at the star's current position, not its year-2000 catalogue position (Barnard's Star has moved about 4.5 arcminutes).
- **Each exposure is at a different wavelength.** Group frames by detector and label them.
- **IRSA can be down.** Retry, cache, and show a clear message.

## 7. Backend results (V04–V06, 2026-11-15)

Code: `backend/app/`. Tests: `backend/tests/` (16 offline tests). Alignment check: `scripts/v05_alignment_check.py`.

- **Search radius is 0.003°**, so the target itself is inside every exposure returned. This gives fewer files than the 0.02° counts in section 2 (Barnard's Star, detector 2: 61 exposures in 3 seasons).
- **Caching works.** Barnard's Star, 10 arcminutes, detector 2: the first run downloaded every cutout; the repeat run downloaded none and took 1.3 s. Over HTTP a finished request is answered in about 2 ms.
- **First-request time from a laptop in India:** about 40 s for 36–45 exposures. The IRSA search took 12–30 s of that.
- **Alignment:** six field stars near Barnard's Star, 61 frames: 90% of position measurements are within 0.21 native pixels (1.3″) of the star's median position. Target was 0.5 pixels.
- **Motion is visible in the aligned frames:** Barnard's Star moves 9.5″ north between August 2025 and August 2026 (catalogue: about 10.4″/yr).
- **Only IMAGE and FLAGS are read for frames.** ZODI is not read: over a field this small it is flat, and subtracting each frame's median background removes it. This halves the number of requests per cutout.
- **Wavelength** at the target comes from the `WCS-WAVE` table, which is the same for every file of a detector and is read once per detector.
- **Repaired pixels:** TRANSIENT, SUR_ERROR, NONFUNC, MISSING_DATA, HOT, COLD, PHANMISS and SNOWBALL pixels are replaced by the median of their neighbours. OVERFLOW and NONLINEAR pixels (cores of very bright stars) are replaced by their brightest neighbour. OUTLIER is left alone, because a moving object might be flagged as one.
- **An incomplete search is not cached.** If part of the IRSA search fails, the answer is returned with a warning and rebuilt on the next request.
- **Known display problem:** some frames have a bright band across part of the field (seen in one Barnard's Star frame from August 2025). Not yet handled.

## 8. Combined visits (V10, 2026-11-15)

- The API has a second view, `mode=seasons`: all exposures of one visit (same detector) are combined into one frame by taking the median of each pixel. The page calls this "Visits combined" and opens in it by default; "Every exposure" is the original view.
- A combined frame mixes the wavelengths within the detector's range, so it is a broad-band image. Its label gives the date range, the number of exposures and the wavelength range.
- Noise falls roughly with the square root of the number of exposures, and one-off artefacts (cosmic-ray hits, the bright band seen in single frames) drop out.
- Barnard's Star, detector 2: three frames (18, 18 and 25 exposures); the star visibly steps north between them.
- WISE 0855, detector 6: the combined frames are much deeper than single exposures, but the object has not been identified in them.
- The starter cache now holds both views for the five targets: 60 frame sets, 79 MB.
- At most 72 exposures per request are still used, so in the R Draconis deep field a combined frame uses only part of the available data.

## 9. Corrected target positions and WISE 0855 (2026-11-15)

- The quick-pick positions were recomputed for epoch 2026.0 (see `docs/targets.md` §0). The old ones were off by 8.4″ (Barnard's Star), 12.5″ (Epsilon Indi B) and 31.5″ (WISE 0855).
- IRSA's search returned 502 errors while the starter cache was rebuilt, so the exposure lists found at the old positions were reused for the new ones. The positions differ by at most 32″ and each exposure covers 3.5°, so the lists should be the same apart from exposures whose edge falls between the two positions.
- At the corrected position, WISE 0855 shows up in combined visits in detectors 5 and 6 at 10–17σ, moving about 8″ west in a year, blended with a fixed background star 4.6″ away. (5 December 2026: forced PSF photometry supersedes the 10–17σ peak values: 7σ in detector 5 and 11.5σ in detector 6 after a null test, with the star, Gaia DR3 5756956644387831296 at 6.7″, fitted separately. See `docs/targets.md` §6.3.1.) `docs/evidence/wise0855_detectors.png` shows panels 2.8 arcminutes wide (rows: detector 6, 5, 3; columns: visits in time order). The star is the bright central object in the detector-3 row.

## 10. Gaia overlay (V12, 2026-11-15)

- `GET /api/gaia?ra=&dec=&fov=` returns up to 400 Gaia DR3 stars brighter than G = 17 around the position, with 2016.0 positions and proper motions. The search circle is wider than the field so that a fast star that has moved into the field since 2016 is still found.
- The catalogue is read from GAVO's mirror (`dc.g-vo.org`, table `gaia.dr3lite`), with ESA's archive as a fallback. ESA's archive and VizieR both timed out from the development machine on 15 November.
- The page moves each star to the frame's date and draws a green circle (the 60 brightest in the field) or an amber circle with the speed for stars faster than 0.2″ per year.
- Checked on Barnard's Star: the amber Gaia marker (10.4″ per year) sits on the star in the August–September 2026 combined frame.
- Epsilon Indi B and WISE 0855 are not in Gaia (too cool and faint), so they move with no marker, which is the case the tool is meant to reveal.
- Gaia stars for the five targets are in the starter cache.

## 11. Difference view (V11, 2026-11-15)

- `mode=difference` returns each later visit minus the first visit, using the same per-visit median images as the combined view. Mid-grey is no change, white is brighter, black is fainter; the scale is ±12 times the noise.
- Barnard's Star (detector 2) shows a clear pair: dark to the south where it was in August 2025, bright to the north where it is in 2026. Epsilon Indi B (detector 3) shows a small clean pair.
- Still stars do not cancel perfectly. They leave small rings, because the two visits sample different wavelengths and the stars fall differently on the 6″ pixels. Very bright stars (and the halo of Epsilon Indi A) leave large residue.
- The starter cache now holds all three views: 90 frame sets.

## 12. Name search, flag panel and message states (V15, V09, V16, 2026-11-15)

- `GET /api/resolve?name=` looks a name up in SIMBAD through CDS Sesame (mirrors at CfA and IDIA, then CDS itself). SIMBAD positions are for epoch 2000, so a star with a known proper motion is moved to today's date: Barnard's Star by 279″, Wolf 359 by 127″.
- Each frame now lists every quality flag present in the field with the share of pixels carrying it; the page adds a plain-language meaning for each.
- Message states checked in the browser against a stand-in server: no images anywhere, no images in this detector, only one visit (difference view), archive search down, server error, server unreachable, name not found.
- **IRSA's image search returned 502 errors through the afternoon of 15 November.** While it is down, only positions already in the cache load; new positions show the "archive is not answering" message with a retry button. The five test targets are unaffected because they ship with the backend.

## 13. Final audit (2026-11-15, 22:30)

- All 90 stored frame sets (5 targets, 6 detectors, 3 views) were requested from the public backend: every one returned frames, valid PNG images, wavelengths and flag summaries. Six were slow only because the backend was waking from sleep (about 55 s); one request failed once with a connection error and worked on retry.
- IRSA's search was answering again (23–26 s per query). A brand-new position (Wolf 359) loaded end to end on the public backend in 104 s: 45 exposures in 3 visits.
- Name lookup now returns the position at epoch 2026.0 rather than today's date, and a result within 2″ of a stored test target is moved onto it. Looking up "Barnard's Star", "Epsilon Indi B", "WISE 0855", "RW Aurigae" or "R Draconis" therefore loads the stored frames at once, without IRSA.
- A scheduled GitHub job asks for the backend's health page every 10 minutes so that Render's free plan does not put it to sleep.

## 14. Follow motion view (shift and stack, 2026-12-05)

New view, `mode=tracked` with `pm_ra`, `pm_dec` (mas/yr) and `parallax` (mas). The request position is the object's position at 2026.0. Each exposure is resampled on a grid widened by the distance the object travels, shifted so that the object's predicted position at that exposure's time (linear motion plus annual parallax, `backend/app/motion.py`) lands on the centre, and cropped back. Each visit is then combined (median), and all visits together. When, for every visit, another visit has the object at least two native pixels (12.3″) away, the median of those visits' exposures is subtracted first, so fixed stars cancel; otherwise nothing is subtracted, because the object would be partly subtracted from itself, and the page says so.

Checked on real data, 5′ field, peak position within 12″ of the centre (east, north, arcseconds), per-visit frames:

| Target | Detector | "Visits combined" (fixed sky) | "Follow motion" |
|---|---|---|---|
| Epsilon Indi B | 3 | (−1.7, +1.2) → (−0.9, +1.3) → (−0.5, −0.4) → (+2.0, −1.7) → (+3.6, −3.2) | (+0.5, −0.5) → (+0.5, −0.1) → (+0.2, −0.6) → (+0.2, −1.2) → (+1.0, −0.6) |
| WISE 0855 | 6 | (+6.3, −0.4) → (+0.2, +0.1) → (−3.6, +1.6) | (+1.2, −0.4) → (−0.5, −0.7) → (−0.1, +0.7) |

Epsilon Indi B drifts 6.9″ across the visits on the fixed sky and stays within 0.9″ when followed. WISE 0855's peak drifts 10″ on the fixed sky (more than predicted, because it is blended with a background star) and stays within 1.7″ when followed; combining all 45 exposures on it raises the peak over pixel noise from 16.8 (best single visit) to 19.1, measured the same way as the overstated values in §9, so only the comparison means anything. Barnard's Star was not a useful check: its saturated, repaired core moves the peak by 2–4″ from visit to visit either way. In all three the object moves less than two pixels between visits, so no sky was subtracted; the synthetic test in `backend/tests/test_tracking.py` covers the subtracted case (a fixed star of peak 30 cancels to below 1.5, and a mover of peak 3 stays on the centre).

## 15. CatWISE overlay (2026-12-05)

- `GET /api/catwise?ra=&dec=&fov=` returns up to 400 CatWISE2020 sources brighter than W2 = 16.5 around the position, brightest at 4.6 µm first, from IRSA's TAP service (table `catwise_2020`). Same search circle as the Gaia overlay. Cached on disk under `catwise/`.
- Positions are the motion-fit positions (`ra_pm`, `dec_pm`) at the catalogue's reference epoch, MJD 57170 (2015.405). Motions (`pmra`, `pmdec`) are converted from arcsec/yr to mas/yr; the RA motion already includes cos δ (Marocco et al. 2021, footnote on notation). If the motion-fit columns are refused, the stationary-fit `ra`, `dec` are used and the response says `"positions": "stationary fit"`.
- CatWISE motions carry tile-level systematics of a few tens of mas/yr relative to Gaia (Marocco et al. 2021, Table 1). Over the ~11 years from 2015.4 to a 2026 frame that is under 0.5″, a tenth of a SPHEREx pixel, so no correction is applied.
- The page draws only CatWISE sources with no Gaia star within 3″ (both moved to 2016.0), as violet diamonds. Sources with W1−W2 ≥ 1, or with W2 but no W1, are labelled with their colour; sources faster than 0.2″/yr are labelled with their speed. At most 40 unlabelled diamonds are drawn.
- Not checked against the live service from the development machine: IRSA's TAP host was not reachable from there on 5 December. The parser, unit conversion, caching and fallback are covered by offline tests (`tests/test_catwise.py`). The table and column names follow IRSA's CatWISE column descriptions and its VO registry entry.
- Not yet in the starter cache, so the first view of each stored target asks IRSA once.

