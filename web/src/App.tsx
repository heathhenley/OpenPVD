import { useCallback, useEffect, useRef, useState } from 'react'
import { BuildingIndex, type Feature, getJson, type Manifest } from './data'
import { Details, MarkDetails } from './Details'
import { MARKER_COLORS, type Mark } from './markers'
import { getAreas } from './records'
import { CityScene, COLORS, type ViewOptions } from './scene'
import { SKIES, type SkyName } from './sky'
import { Stick } from './Stick'
import { makeTheme, THEMES, type ThemeName } from './themes'

const FRAGMENT = 'b'
const INITIAL: ViewOptions = { look: 'real', sky: 'live', shape: 'mesh', insetWalls: false, outlines: false, colors: null, stops: false, places: false }

function idFromUrl(): string | null {
	return new URLSearchParams(location.hash.slice(1)).get(FRAGMENT)
}

function writeUrl(id: string | null) {
	const hash = id ? `#${new URLSearchParams({ [FRAGMENT]: id })}` : ''
	history.replaceState(null, '', location.pathname + location.search + hash)
}

export function App() {
	const host = useRef<HTMLDivElement>(null)
	const city = useRef<CityScene>(null)
	const [manifest, setManifest] = useState<Manifest | null>(null)
	const [progress, setProgress] = useState(0)
	const [ready, setReady] = useState(false)
	const [error, setError] = useState<string | null>(null)
	const [notice, setNotice] = useState<string | null>(null)
	const [selected, setSelected] = useState<Feature | null>(null)
	const [mark, setMark] = useState<Mark | null>(null)
	const [theme, setTheme] = useState<ThemeName | 'source' | ''>('')
	const [options, setOptions] = useState<ViewOptions>(INITIAL)
	const [walking, setWalking] = useState(false)
	const [street, setStreet] = useState<string | null>(null)
	const [conditions, setConditions] = useState('')

	const select = useCallback((feature: Feature | null) => {
		city.current?.select(feature?.id ?? null)
		setSelected(feature)
		setMark(null)
		setNotice(null)
		writeUrl(feature?.id ?? null)
	}, [])

	useEffect(() => {
		let cancelled = false
		let restore = async () => {}
		async function start() {
			const [loaded, index] = await Promise.all([getJson<Manifest>('manifest.json'), BuildingIndex.load()])
			if (cancelled) return
			setManifest(loaded)
			const scene = await CityScene.create(host.current!, loaded, index, setProgress)
			if (cancelled) return scene.dispose()
			city.current = scene
			// Read by the smoke test, which measures frames and checks fixed camera poses.
			Object.assign(window, { openpvd: scene })
			scene.onStreet = setStreet
			scene.sky.onStatus = setConditions
			scene.apply(INITIAL)
			// Details arrive with the tile, so only the latest request may change the selection.
			let latest = 0
			const find = async (id: string | null) => {
				const request = ++latest
				const feature = id ? await index.feature(id) : null
				if (cancelled || request !== latest) return false
				select(feature)
				return feature
			}
			const failed = () => setNotice('The details for this building did not load. Check your connection and try again.')
			scene.onPick = (id) => void find(id).catch(failed)
			scene.onMark = (mark) => {
				latest++
				select(null)
				setMark(mark)
			}
			restore = async () => {
				const id = idFromUrl()
				if (!id) return
				const feature = await find(id).catch(failed)
				if (feature === false || feature === undefined) return
				if (feature) {
					scene.focus(feature)
					setWalking(false)
				}
				else setNotice(`This link points to “${id}”, which is not in the current data. Pick another building to continue.`)
			}
			await restore()
			if (cancelled) return
			window.addEventListener('hashchange', restore)
			requestAnimationFrame(() => {
				performance.mark('openpvd-ready')
				setReady(true)
			})
		}
		start().catch((e: unknown) => {
			if (!cancelled) setError(e instanceof Error ? e.message : String(e))
		})
		return () => {
			cancelled = true
			window.removeEventListener('hashchange', restore)
			city.current?.dispose()
			city.current = null
		}
	}, [select])

	useEffect(() => {
		const onKey = (e: KeyboardEvent) => e.key === 'Escape' && select(null)
		window.addEventListener('keydown', onKey)
		return () => window.removeEventListener('keydown', onKey)
	}, [select])

	const latestOptions = useRef(INITIAL)
	const change = (patch: Partial<ViewOptions>) => {
		const next = { ...latestOptions.current, ...patch }
		latestOptions.current = next
		setOptions(next)
		city.current?.apply(next)
	}

	/** Data that arrives after a choice is applied only if that is still the latest choice. */
	const choice = useRef(0)
	const colorBy = async (name: typeof theme) => {
		const request = ++choice.current
		setTheme(name)
		try {
			const colors = name === '' || name === 'source' ? name || null : makeTheme(name, await getAreas())
			// A map covers the walls, so it is drawn on the plain model.
			if (request === choice.current) change({ colors, ...(name && { look: 'model' as const }) })
		} catch {
			if (request !== choice.current) return
			setTheme('')
			setNotice('The map colors did not load. Check your connection and try again.')
		}
	}
	const showMarks = async (kind: Mark['kind'], on: boolean) => {
		change({ [kind]: on })
		if (!on) return
		try {
			await city.current?.loadMarkers(kind)
			city.current?.apply(latestOptions.current)
		} catch {
			change({ [kind]: false })
			setNotice('The dots did not load. Check your connection and try again.')
		}
	}
	const realistic = () => {
		choice.current++
		setTheme('')
		change({ look: 'real', colors: null })
	}

	const walk = async (on: boolean) => {
		if (on) {
			if (options.look === 'model') realistic()
			await city.current?.walk(selected)
			// On phones the details would cover the street.
			if (selected) select(null)
		} else city.current?.home()
		setWalking(on)
	}

	const counts = manifest?.counts
	const blocks = options.shape === 'block'
	const model = options.look === 'model'
	return (
		<main>
			<div ref={host} className="view" />

			<header className="card title">
				<h1>OpenPVD</h1>
				<p>{manifest?.title ?? 'Providence, Rhode Island'}</p>
				{manifest?.data_kind === 'test' && <p className="badge">Test data</p>}
				{!!counts?.outline_only && (
					<p className="partial">
						<i style={{ background: COLORS.outline_only }} />
						Partial data: {counts.outline_only} of {counts.buildings.toLocaleString()} buildings have no height
					</p>
				)}
			</header>

			{ready && counts && walking && (
				<section className="card walking" aria-label="Walking">
					<p className="street">{street ?? 'Off the street'}</p>
					<p className="hint keys">WASD or arrows to walk, Shift to run, drag to look. Click a building for details.</p>
					<p className="hint touch">Use the stick to walk and drag to look. Tap a building for details.</p>
					<SkyPicker sky={options.sky} conditions={conditions} onChange={(sky) => change({ sky })} />
					<button type="button" onClick={() => walk(false)}>Back to the overview</button>
				</section>
			)}
			{ready && walking && <Stick onMove={(forward, right) => city.current?.walker.steer(forward, right)} />}

			{ready && counts && !walking && (
				<section className="card controls" aria-label="View controls">
					<button type="button" className="primary" onClick={() => walk(true)}>
						{selected && selected.geometry !== 'outline_only' ? 'Walk to this building' : 'Walk around'}
					</button>
					<div className="segments" role="group" aria-label="Look">
						<button type="button" aria-pressed={!model} onClick={realistic}>
							Realistic
						</button>
						<button type="button" aria-pressed={model} onClick={() => change({ look: 'model' })}>
							Plain model
						</button>
					</div>
					{!model && <SkyPicker sky={options.sky} conditions={conditions} onChange={(sky) => change({ sky })} />}
					{manifest.inset && !(model && blocks) && (
						<label>
							<input type="checkbox" checked={options.insetWalls} onChange={(e) => change({ insetWalls: e.target.checked })} />
							Roof overhangs
						</label>
					)}
					{model && (
						<>
							<div className="segments" role="group" aria-label="Building shape">
								<button type="button" aria-pressed={!blocks} onClick={() => change({ shape: 'mesh' })}>
									LiDAR roofs
								</button>
								<button type="button" aria-pressed={blocks} onClick={() => change({ shape: 'block' })}>
									Simple blocks
								</button>
							</div>
							{blocks && (
								<p className="hint">
									{counts.comparable.toLocaleString()} buildings compared: each footprint raised to its roof peak.
								</p>
							)}
							<label>
								<input type="checkbox" checked={options.outlines} onChange={(e) => change({ outlines: e.target.checked })} />
								Footprint outlines
							</label>
							{options.colors === 'source' && (
								<ul className="key">
									<li><i style={{ background: COLORS.native_mesh }} />3D source mesh <b>{(blocks ? 0 : counts.native_mesh).toLocaleString()}</b></li>
									<li><i style={{ background: COLORS.extrusion }} />Extruded footprint <b>{(blocks ? counts.comparable : counts.extrusion).toLocaleString()}</b></li>
									<li><i style={{ background: COLORS.outline_only }} />Height missing <b>{counts.outline_only}</b></li>
								</ul>
							)}
						</>
					)}
					<label className="pick">
						Color by
						<select value={theme} onChange={(e) => colorBy(e.target.value as typeof theme)}>
							<option value="">Nothing</option>
							{Object.entries(THEMES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
							<option value="source">Shape source</option>
						</select>
					</label>
					{options.colors && options.colors !== 'source' && (
						<ul className="key long" aria-label="Color key">
							{options.colors.legend.map(({ label, color, count }) => (
								<li key={label}><i style={{ background: color }} />{label} <b>{count.toLocaleString()}</b></li>
							))}
						</ul>
					)}
					<div className="marks">
						{([['places', 'Places'], ['stops', 'Bus stops']] as const).map(([kind, label]) => (
							<label key={kind}>
								<input type="checkbox" checked={options[kind]} onChange={(e) => showMarks(kind, e.target.checked)} />
								<i className="dot" style={{ background: MARKER_COLORS[kind] }} />
								{label}
							</label>
						))}
					</div>
					<button type="button" className="reset" onClick={() => city.current?.home()}>
						Reset view
					</button>
				</section>
			)}

			{mark && (
				<MarkDetails mark={mark} onClose={() => setMark(null)} onBuilding={(id) => city.current?.onPick(id)} />
			)}
			{selected && manifest && city.current && (
				<Details
					index={city.current.index}
					feature={selected}
					manifest={manifest}
					onClose={() => select(null)}
					onZoom={() => {
						city.current?.focus(selected)
						setWalking(false)
					}}
				/>
			)}

			{notice && (
				<div className="card notice" role="status">
					<p>{notice}</p>
					<button
						type="button"
						onClick={() => {
							setNotice(null)
							writeUrl(null)
						}}
					>
						Dismiss
					</button>
				</div>
			)}

			{!ready && !error && (
				<div className="card loading" role="status">
					<p>Loading the city</p>
					<progress value={progress} max={1} />
				</div>
			)}
			{error && (
				<div className="card loading" role="alert">
					<p><b>The scene could not load.</b></p>
					<p>{error}</p>
					<button type="button" onClick={() => location.reload()}>Try again</button>
				</div>
			)}

			{manifest && (
				<details className="credits">
					<summary>Data: © OpenStreetMap contributors, City of Providence, RIGIS, USGS, Fugro, URI, RIPTA</summary>
					<ul>
						{manifest.sources.map((s) => (
							<li key={s.id}>
								<a href={s.page} target="_blank" rel="noreferrer">{s.title}</a>
								{` · ${s.vintage}. ${s.credit}. ${s.terms}`}
							</li>
						))}
					</ul>
					<p>
						Building shapes, ground and bridge heights, roofs, and tree positions and sizes come from surveys. Windows,
						storefronts, branches and street widths are invented. Wall materials are estimated from the aerial photo
						where it shows them and guessed elsewhere, including most house colors.
						Property facts are the city’s own records, joined to buildings by location. They can be wrong or out of date,
						and zoning shown here is not a legal determination.
						Weather comes from the National Weather Service at T. F. Green Airport, or Open-Meteo. Build {manifest.build_id}.
					</p>
					<p>
						Wall textures, sky and weather code adapted from{' '}
						<a href="https://github.com/burhanazeem/open-cambridge" target="_blank" rel="noreferrer">Open Cambridge</a> (MIT).
					</p>
				</details>
			)}
		</main>
	)
}

function SkyPicker(props: { sky: SkyName; conditions: string; onChange: (sky: SkyName) => void }) {
	return (
		<div className="sky">
			<label>
				Sky
				<select value={props.sky} onChange={(e) => props.onChange(e.target.value as SkyName)}>
					{Object.entries(SKIES).map(([value, label]) => (
						<option key={value} value={value}>{label}</option>
					))}
				</select>
			</label>
			<p className="hint" role="status">{props.conditions}</p>
		</div>
	)
}
