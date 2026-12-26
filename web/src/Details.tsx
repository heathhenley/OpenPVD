import { useState } from 'react'
import type { Feature, Manifest } from './data'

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
	if (f.crosses_boundary) out.push('This building crosses the edge of the study area and is shown whole.')
	return out
}

export function Details(props: { feature: Feature; manifest: Manifest; onClose: () => void; onZoom: () => void }) {
	const { feature: f, manifest } = props
	const [copied, setCopied] = useState<string | null>(null)
	const source = manifest.sources.find((s) => s.role === 'buildings')!
	const notes = cautions(f)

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
				<h2>{f.name ?? 'Unnamed building'}</h2>
				<p className="id">{f.id}</p>
				<dl>
					<dt>Height</dt>
					<dd className="big">{height(f.height_m)}</dd>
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
					{f.name_source && (
						<>
							<dt>Name from</dt>
							<dd>
								<a href={f.name_source} target="_blank" rel="noreferrer">Wikipedia</a>
							</dd>
						</>
					)}
				</dl>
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
