import { useEffect, useState } from 'react'
import type { BuildingIndex, Feature, Manifest } from './data'
import type { Mark } from './markers'
import { type BuildingRecords, getRecords, type Lot } from './records'

const GEOMETRY = {
	native_mesh: 'LiDAR-derived 3D mesh',
	extrusion: 'Extruded footprint',
	outline_only: 'Footprint only',
} as const

const WALL_BASIS = {
	reviewed: 'checked against',
	aerial: 'estimated from the wall color in the aerial photo',
	size: 'a guess from the building’s size',
} as const

function walls({ facade }: Feature): string {
	if (!facade) return 'Unknown'
	const name = facade.material[0].toUpperCase() + facade.material.slice(1)
	const source = facade.source ? ` ${facade.source[0].toLowerCase()}${facade.source.slice(1)}` : ''
	return `${name}, ${WALL_BASIS[facade.basis]}${source}`
}

const FEET_PER_METER = 3937 / 1200

function height(meters: number | null): string {
	return meters === null ? 'Unknown' : `${meters.toFixed(1)} m · ${Math.round(meters * FEET_PER_METER)} ft`
}

function cautions(f: Feature): string[] {
	const out: string[] = []
	if (f.flags.includes('missing_height')) {
		out.push('The source has a footprint but no 3D model or height here, so only the outline is drawn.')
	}
	if (f.flags.includes('peak_differs_from_source')) {
		const gap = f.height_m! - f.source_height_m!
		out.push(
			gap < 0
				? `The mesh stops ${(-gap).toFixed(1)} m below the height recorded in the source, so a thin top may be missing.`
				: `The mesh rises ${gap.toFixed(1)} m above the height recorded in the source, so the roof may contain a spike.`,
		)
	}
	if (f.flags.includes('source_id_conflict')) {
		out.push('The mesh carries another building’s ID in the source. It was matched to this footprint by shape.')
	}
	if (f.flags.includes('no_footprint_match')) out.push('No footprint matches this mesh.')
	if (f.crosses_boundary) out.push('This building crosses the city line and is shown whole.')
	return out
}

/** The buildings were scanned this year, so anything newer may not be the shape on screen. */
const SCANNED = 2022
/** Bus stops farther than this are not worth calling near. */
const NEAR_STOP_M = 800

const dollars = (value: number) => value.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })

/** Feet nearby and miles farther off, as people here say it. */
function distance(meters: number): string {
	const feet = meters * FEET_PER_METER
	return feet < 1000 ? `${Math.max(10, Math.round(feet / 10) * 10)} ft` : `${(feet / 5280).toFixed(1)} mi`
}

function LotFacts({ lot }: { lot: Lot }) {
	const facts: [string, React.ReactNode][] = [
		['Tax class', lot.use],
		['Year built', lot.year],
		['Floors', lot.floors],
		['Units', lot.units! > 1 && lot.units],
		['Interior area', lot.area_ft2 && `${lot.area_ft2.toLocaleString()} sq ft`],
		['Assessed', lot.value && dollars(lot.value)],
		['In 1940', lot.card && <a href={lot.card} target="_blank" rel="noreferrer">Assessor’s card (PDF)</a>],
	]
	return (
		<dl>
			{facts.map(([name, value]) => !!value && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
		</dl>
	)
}

function Property({ records: r }: { records: BuildingRecords }) {
	const { lots, stop } = r
	const newer = lots.filter((l) => l.year! > SCANNED)
	return (
		<>
			{lots.length === 1 && <LotFacts lot={lots[0]} />}
			{lots.length > 1 && (
				<div className="lots">
					<p className="hint">This shape covers {lots.length} properties.</p>
					{lots.map((lot, i) => (
						<details key={i} open={i === 0}>
							<summary>{lot.address ?? 'No address'}</summary>
							<LotFacts lot={lot} />
						</details>
					))}
				</div>
			)}
			{!lots.length && <p className="caution">No property record matches this building.</p>}
			{r.minor && <p className="caution">This is a smaller building on its lot, such as a garage. The facts above describe the property’s main building.</p>}
			{newer.length > 0 && <p className="caution">The city lists a building from {newer[0].year} here. The shape was scanned in {SCANNED} and may show what stood before.</p>}
			<dl>
				{r.places.length > 0 && <div><dt>Here</dt><dd>{r.places.map((p) => <span className="place" key={p[0]}>{p[1]}</span>)}</dd></div>}
				<div><dt>Neighborhood</dt><dd>{r.neighborhood ?? 'Unknown'}</dd></div>
				<div>
					<dt>Council ward</dt>
					<dd>
						{r.ward ? <>Ward {r.ward} · <a href="https://council.providenceri.gov/council/members/" target="_blank" rel="noreferrer">Councilors</a></> : 'Unknown'}
					</dd>
				</div>
				<div><dt>Zoning</dt><dd>{r.zone ? `${r.zone[0]}, ${r.zone[1]}` : 'Unknown'}</dd></div>
				{r.district && <div><dt>Historic district</dt><dd>{r.district}</dd></div>}
				{stop.meters < NEAR_STOP_M && (
					<div>
						<dt>Nearest bus</dt>
						<dd>{stop.name}, {distance(stop.meters)} <Routes names={stop.routes} /></dd>
					</div>
				)}
			</dl>
		</>
	)
}

function Routes({ names }: { names: string[] }) {
	return <span className="routes" aria-label={`Routes ${names.join(', ')}`}>{names.map((n) => <b key={n}>{n}</b>)}</span>
}

/** What a dot on the map stands for. */
export function MarkDetails({ mark, onClose, onBuilding }: { mark: Mark; onClose: () => void; onBuilding: (id: string) => void }) {
	const building = mark.kind === 'places' ? mark.at[5] : null
	return (
		<aside className="card details" aria-label={mark.kind === 'stops' ? 'Bus stop' : 'Place'}>
			<button type="button" className="close" onClick={onClose} aria-label="Close details">×</button>
			<div className="scroll">
				<h2>{mark.at[1]}</h2>
				{mark.kind === 'stops' ? (
					<p className="id">Bus stop <Routes names={mark.at[4]} /></p>
				) : (
					<p className="id">
						{mark.at[2]} · <a href={`https://www.openstreetmap.org/${mark.at[0]}`} target="_blank" rel="noreferrer">OpenStreetMap</a>
					</p>
				)}
				{building && (
					<div className="actions">
						<button type="button" onClick={() => onBuilding(building)}>About this building</button>
					</div>
				)}
			</div>
		</aside>
	)
}

export function Details(props: { feature: Feature; index: BuildingIndex; manifest: Manifest; onClose: () => void; onZoom: () => void }) {
	const { feature: f, index, manifest } = props
	const [copied, setCopied] = useState<string | null>(null)
	const source = manifest.sources.find((s) => s.role === 'buildings')!
	const notes = cautions(f)
	const [loaded, setLoaded] = useState<{ id: string; records: BuildingRecords | null } | null>(null)
	useEffect(() => {
		let current = true
		getRecords(index, f).then(
			(records) => current && setLoaded({ id: f.id, records }),
			() => current && setLoaded({ id: f.id, records: null }),
		)
		return () => {
			current = false
		}
	}, [index, f])
	const waiting = loaded?.id !== f.id
	const records = waiting ? null : loaded!.records
	const address = records?.lots[0]?.address

	const share = async () => {
		try {
			await navigator.clipboard.writeText(location.href)
			setCopied(f.id)
		} catch {
			prompt('Copy this link', location.href)
		}
	}

	return (
		<aside className="card details" aria-label="Building details">
			<button type="button" className="close" onClick={props.onClose} aria-label="Close details">
				×
			</button>
			<div className="scroll">
				<h2>{f.name ?? address ?? (waiting ? 'Loading' : 'Unnamed building')}</h2>
				{f.name && address && <p className="id">{address}</p>}
				{records && <Property records={records} />}
				{!waiting && !records && <p className="caution">The property records did not load. Close this card and pick the building again.</p>}
				<details className="model">
				<summary>Height {height(f.height_m)}</summary>
				<dl>
					<dt>Height method</dt>
					<dd>{f.height_method ?? 'Unknown'}</dd>
					<dt>Height in source</dt>
					<dd>{height(f.source_height_m)}</dd>
					<dt>Base elevation</dt>
					<dd>{f.base_elevation_m === null ? 'Unknown' : `${f.base_elevation_m.toFixed(1)} m NAVD88`}</dd>
					<dt>Shape</dt>
					<dd>{GEOMETRY[f.geometry]}</dd>
					<dt>Roof type</dt>
					<dd>{f.roof_type ?? 'Unknown'}</dd>
					<dt>Walls</dt>
					<dd>{walls(f)}. Windows are illustrative.</dd>
					<dt>Footprint match</dt>
					<dd>{f.match ? `${Math.round(f.match.score * 100)}% overlap` : 'No mesh to match'}</dd>
					<dt>Surveyed</dt>
					<dd>{source.vintage}</dd>
					<dt>Source</dt>
					<dd>
						<a href={source.page} target="_blank" rel="noreferrer">{source.title}</a>
					</dd>
					<dt>Building ID</dt>
					<dd>{f.id}</dd>
					{f.name_source && (
						<>
							<dt>Name from</dt>
							<dd>
								<a href={f.name_source} target="_blank" rel="noreferrer">Wikipedia</a>
							</dd>
						</>
					)}
				</dl>
				</details>
				{notes.map((note) => (
					<p className="caution" key={note}>{note}</p>
				))}
				<div className="actions">
					<button type="button" onClick={props.onZoom}>Zoom in</button>
					<button type="button" onClick={share}>{copied === f.id ? 'Link copied' : 'Copy link'}</button>
				</div>
			</div>
		</aside>
	)
}
