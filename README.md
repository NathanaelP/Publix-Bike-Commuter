# Publix Bike Commuter

Bicycle routes, travel times and turn-by-turn directions from **Club Cortile
Circle, Kissimmee FL** to every Publix within **30 miles** — 111 stores — as an
offline-capable web app you can install on an Android phone.

Routes prefer the sidewalk network over the trunk highways, which is both legal
here and a great deal safer. See [Why sidewalks](#why-sidewalks) below.

![app icon](icons/icon-192.png)

## What it does

- **Map of all 111 stores** within 30 miles, each pin labelled with its real
  Publix store number (home store **#1607 Sunrise City Plaza** picked out in
  red).
- **Tap a store → the route draws itself**, with distance, ride time and an
  arrival clock time.
- **Two routes per store.** *Balanced* is the sensible everyday line;
  *Avoid traffic* leans harder on sidewalks and paths, and will detour to stay
  off fast roads.
- **"What you're riding on."** Every route is broken down by road class —
  bike path, residential, arterial, trunk highway — with the mileage and
  whether there's a bike lane. This is Florida; a five-minute saving that puts
  you on US‑192 with no shoulder is not a saving.
- **Pace slider.** Every time is route distance ÷ the pace you set, in half-mph
  steps, so you can plan around how fast *you* actually ride.
- **Turn-by-turn directions** with real street names, on every route: planned,
  re-routed mid-ride, and the trip home. Sidewalks and crossings are named by the
  road they follow or cross ("the sidewalk along US 192").
- **Navigate mode** follows your GPS, counts down to the next turn, and
  re-routes if you come off the line. The map turns so the way you're riding
  points up (tap the compass to switch to north-up), and the screen stays on.
- **Go Home.** At a store, tap **Go Home** to navigate from that store back
  home. It plans a fresh route (one-way streets differ on the way back); with no
  signal it uses the saved route in reverse. Ending the trip returns the app to
  its default, home → store.
- **Ride log.** Every navigated ride is recorded, and the record button on the
  map records any other ride. **My rides** lists each one with its real distance,
  moving time and average speed next to what the app planned. **Show on map**
  draws your track over the planned route and says how much of it you followed.
  **Share GPX** sends the track to email, Drive or another app. **Use … mph**
  sets the pace slider to your real average. Rides stay on the phone, and an
  unfinished ride is recovered if the app is closed mid-ride. Recording needs the
  app open: it pauses while you are in another app, such as Google Maps.
- **Hand off to Google Maps** at any point. It opens straight into one
  continuous bike trip to the store, with no stops along the way. Google picks
  its own bike route, which may differ a little from the planned one.
- **Works with no signal.** All district routes, directions and store details
  are baked in; map tiles cache as you view them.

## Install it on your phone

The app is a PWA, so it installs from the browser — no Play Store, no sideloading.

1. Push to `main` (or run the **Deploy to GitHub Pages** workflow by hand from
   the Actions tab). It turns Pages on for the repo itself and publishes; the
   run's summary shows the published URL.
2. Open that URL in **Chrome on your Android phone**.
3. Menu (⋮) → **Add to Home screen** / **Install app**.

If the deploy fails with **`Create Pages site failed. Error: Resource not
accessible by integration`**, the workflow could not switch Pages on by itself:
a workflow's `GITHUB_TOKEN` is allowed to publish to Pages but not to create the
Pages site, which needs repository-admin rights. Set it once by hand under
**Settings → Pages → Source: GitHub Actions**, then re-run the workflow from the
Actions tab. Once the site exists, `enablement: true` simply finds it and every
later push deploys on its own.

It then launches full-screen with its own icon, keeps working offline, and can
use GPS for navigation.

> Location and install both require HTTPS. GitHub Pages provides it; opening
> `index.html` off the filesystem will not work.

### Android app (APK)

`apk/` wraps the web app as a real Android app with
[Capacitor](https://capacitorjs.com). Every store, route and turn list is
bundled inside the APK, so it works with no signal; only the map tiles and live
re-routing need a connection.

**Get it on your phone:** open the
[android-latest release](https://github.com/NathanaelP/Publix-Bike-Commuter/releases/tag/android-latest)
in Chrome on the phone, download `publix-bike.apk`, open it, and allow Chrome to
install apps when Android asks. The `Build Android APK` workflow rebuilds it on
every change to the app or its data.

Inside the app, *Google Maps* opens the Google Maps app, *Call* opens the
dialer, and *Navigate* asks for location permission the first time.

The APK is signed with a throwaway debug key, which is fine for installing on
your own phone. Each build machine has its own key, though, so if Android says
"App not installed" when updating, uninstall the old copy first; you only lose
your saved pace and units.

Build it locally (needs Node 22+, Java 21 and the Android SDK in `ANDROID_HOME`):

```bash
cd apk && npm ci && npm run apk
# -> apk/android/app/build/outputs/apk/debug/app-debug.apk
```

`tools/make_android_icons.mjs` regenerates the launcher icons and splash screen.

## Run it locally

```bash
python3 -m http.server 8000
# then open http://localhost:8000
```

A plain static server is all it needs — there is no build step.

## Where the data comes from

| Data | Source |
|---|---|
| Store numbers, names, addresses, hours, phone | Publix's own store locator (`services.publix.com`) — the same directory publix.com uses |
| Store building positions | OpenStreetMap |
| Roads, bike lanes, surfaces | OpenStreetMap |
| Bicycle routing and durations | [BRouter](https://brouter.de), cycling profiles over OSM data |
| Map tiles | OpenStreetMap standard tiles |

Store data © Publix Super Markets. Map data © OpenStreetMap contributors, ODbL.

## Regenerating the data

```bash
python3 tools/make_profiles.py    # regenerate routing profiles -> tools/profiles/
python3 tools/fetch_stores.py     # refresh the store list  -> data/stores.json
python3 tools/build_routes.py     # recompute every route   -> data/routes*
python3 tools/build_streets.py    # street names for turns  -> data/streets.json
python3 tools/make_chart.py       # rebuild the time chart  -> docs/ROUTES.md
python3 tools/make_artifact.py    # rebuild the standalone map
```

`build_routes.py --resume` continues an interrupted run.

Street names are added by the app itself, from `data/streets.json`: the named
roads within about 500 m of any route, fetched from Overpass in small
cached tiles by `build_streets.py`. Naming in the app, rather than at build
time, is what lets live re-routes (BRouter returns no names) and the route home
have names too, with or without signal. Each turn is named after what the route
rides on just past it, so a turn at a corner names the street you turn onto,
not the one you leave.

### How the route data is laid out

111 stores of geometry is too much to load at once on a phone, so it is split:

| File | Holds | When it loads |
|---|---|---|
| `data/stores.json` | every store's identity and position | at boot |
| `data/routes-index.json` | distance, duration and road mix per store | at boot |
| `data/streets.json` | named roads along the routes, for turn directions | just after boot |
| `data/routes/<store>.json` | that store's geometry and turn list | when you open the store |

The service worker precaches the first three and keeps each route file after its
first view, so a store you have opened stays available with no signal.

`tools/make_icons.mjs` regenerates the app icons (needs `npm i playwright`).

### Changing the home address or the radius

Both live at the top of `tools/fetch_stores.py`:

```python
START = (28.328194, -81.464348)   # Club Cortile Circle
DISTRICT_RADIUS_KM = 48.28        # 30 miles
MAP_RADIUS_KM = 48.28
```

Change them, re-run the scripts above, and the app picks it up.

## Why sidewalks

BRouter's stock cycling profiles encode German and EU road law, under which
riding on a footway is forbidden unless it is signed for bicycles. In
`trekking.brf` that is one line:

```
else if vehicle= then ( if highway=footway then false else defaultaccess )
```

Any `highway=footway` with no explicit `bicycle=` tag is access-denied. Around
Kissimmee that rules out almost the entire sidewalk network — of 8,700+ mapped
footways in the core area, 3,400+ tagged `footway=sidewalk`, only about 170
carry any bicycle tag at all. The router's answer was to put the rider on
US-192.

Florida law runs the other way: **§316.2065(9)–(11) permits riding on sidewalks**
unless a local ordinance forbids it, with the rider taking on the rights and
duties of a pedestrian. `tools/make_profiles.py` generates two profiles that
encode that, and re-price the fast roads to match how they actually ride.

The difference is not subtle. Store **#1431 Water Tower Shoppes**, same distance
and the same 24 minutes either way:

| | Trunk highway | Sidewalk |
|---|---|---|
| stock `trekking` | 3.61 mi (69%) | 0 |
| `florida-balanced` | **0** | 4.54 mi (87%) |

Ways tagged `bicycle=no` are still refused, so genuine local bans are respected.

Sidewalks are not free of risk — they trade exposure to fast traffic for
conflicts at driveways and intersections — so they are rated *good* rather than
*best* in the road mix, below a quiet residential street or a proper bike path.

### Main-road sidewalks over side streets

Riding it showed the first profiles leaned too hard on side streets: they would
zig-zag through neighbourhoods to save a few metres, onto streets with no
sidewalk or a narrow one, when the main road had a broad, continuous sidewalk.
The profiles now read OpenStreetMap's sidewalk tags:

| Way | Priced as |
|---|---|
| `footway=sidewalk`, or a road tagged `sidewalk=both/left/right/yes/separate` | a sidewalk — the best everyday option, whatever the traffic beside it |
| a main road with a bike lane and no sidewalk tags | probably has a sidewalk (modern arterials nearly always do) |
| a side street with no sidewalk tags | a little above a known sidewalk |
| any road tagged `sidewalk=no` | dearer — you are in the traffic lane — and much dearer on through roads |

So #1179 Pleasant Hill Commons now goes US 192 → Hoagland Boulevard → Pleasant
Hill Road instead of through side streets, and #1607 and #812 keep to Vineland
Road. Sidewalk *width* is almost never mapped, so "broad" cannot be told apart
from "narrow"; where a road you know has good sidewalks is routed around, the
fix is to add `sidewalk=both` to it in OpenStreetMap (the StreetComplete app on
Android asks exactly that question), and BRouter picks it up within days.

### No shortcuts through parks

Parks close, often at dusk, so a trail through one is a shortcut that may not
exist when you ride. Two layers keep routes out:

- `tools/build_routes.py` checks every route against OpenStreetMap's park,
  nature-reserve and protected-area outlines. Any path a route takes inside one,
  away from public roads (a sidewalk along a road that crosses a park is fine),
  gets a BRouter no-go point, and the route is planned again until none do. The
  points are saved to `data/avoid.json`, and the app sends them with every live
  re-route.
- Live re-routes can start anywhere, so the build also blocks every path inside
  the sizeable parks within 15 km of home that lie near a route — Shingle
  Creek Regional Park among them — with a no-go point every 100 m, nearest home
  first, up to 450 points (gated theme parks and zoos are left out: their paths
  are private anyway). `build_routes.py --park-blocks-only` refreshes them.
  Even BRouter's stock bike profile, which heads straight for the Shingle Creek
  trail, goes round with these in place.
- The profiles triple the cost of footpaths and trails in green areas, as a
  last line of defence further out.

## About the store set

Publix's internal district rosters aren't published anywhere I can read, so
**the store set here is geographic, not official**: every Publix within 30 miles
straight-line of Club Cortile Circle, which comes to 111 stores reaching
Orlando, Winter Haven, Clermont, Oviedo and Lake Mary.

To change it, edit `tools/fetch_stores.py`, or build a hand-picked set:

```bash
python3 tools/build_routes.py --refs 1607 1431 812 1194 707
```

## The travel times

Every time is **distance divided by your pace**, and nothing else:

    ride time = route distance ÷ pace

The pace slider runs 5–18 mph in half-mph steps (8–30 km/h in whole km/h steps
when the units are set to km), and the number on the slider is the number used —
10 mph is 10 mph, not a rounded 16 km/h. The same formula drives the list, the
store detail, the "arrive by" clock and the live ETA while navigating, so they
always agree.

BRouter's own duration estimate is not used. At the pace you pick, it would
cancel out of the sum anyway, and pretending it adds nuance about turns or
surfaces would be false precision.

It is **moving time**. It excludes waiting at signalised crossings — on routes
that cross US‑192 or John Young Parkway, add a few minutes — and any stops you
make along the way.

Full chart of every store: **[docs/ROUTES.md](docs/ROUTES.md)**.

## The standalone map

`docs/district-map.html` is a single self-contained file — the same stores,
routes, times and directions, drawn on a vector map built from the real road
network. It has no tile server and no routing API behind it, so it opens from a
phone, a USB stick or an email attachment and keeps working with no connection
at all. Open it in any browser; nothing to install.

## Ride safe

Most routes now stay off the trunk highways entirely, but not all of them can —
some corridors have no sidewalk and no alternative. The app flags every such
stretch and says whether a bike lane is mapped there. Check the "What you're
riding on" panel before committing to a route you haven't ridden.

Sidewalk riding has its own hazards: drivers pulling out of driveways and
turning at intersections often aren't looking for someone moving at bike speed
on the footpath. Slow down at crossings.
