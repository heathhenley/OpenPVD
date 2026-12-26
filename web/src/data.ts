export type GeometryKind = 'native_mesh' | 'extrusion' | 'outline_only'
export type Vec3 = [number, number, number]

export interface Facade {
	material: 'brick' | 'wood' | 'stucco' | 'stone' | 'metal' | 'glass'
	tone: number
	color: string | null
	shops: boolean
	/** A photo review, the color seen in the aerial photo, or only the building's size. */
	basis: 'reviewed' | 'aerial' | 'size'
	source: string | null
}

export interface Feature {
	id: string
	name: string | null
	name_source?: string
	geometry: GeometryKind
	height_m: number | null
	base_elevation_m: number | null
	height_method: string | null
	source_height_m: number | null
	comparison_id: string | null
	match: { method: string; score: number } | null
	sources: { layer: string; id: number; objectid?: number }[]
	roof_type: string | null
	roof_rmse_m: number | null
	crosses_boundary: boolean
	depth_below_base_m: number | null
	flags: string[]
	bounds: [Vec3, Vec3]
	facade?: Facade
	triangles: number
}

export interface Manifest {
	title: string
	data_kind: 'real' | 'test'
	build_id: string
	tiles: { size_m: number; step_m: number; bytes: number }
	/** House walls moved in from the roof edge: how far, and the tiles that have such houses. Older builds have none. */
	inset?: { wall_m: number; houses: number; bytes: number; tiles: string[] }
	/** Coarse terrain and one photo of the city with its surroundings. */
	wide: { extent_m: [west: number, north: number, east: number, south: number]; step_m: number; columns: number; rows: number }
	looks: [Facade['material'], tone: number][]
	sources: { id: string; role: string; title: string; vintage: string; page: string; credit: string; terms: string }[]
	assets: Record<string, { path: string; bytes: number }>
	counts: { buildings: number; native_mesh: number; extrusion: number; outline_only: number; comparable: number }
	camera: { position: Vec3; target: Vec3 }
	walk: { start: [number, number]; look_at: [number, number] }
}

export const DATA_URL = `${import.meta.env.BASE_URL}data/providence/`

async function get(name: string): Promise<Response> {
	const response = await fetch(DATA_URL + name)
	// Vite answers unknown paths with index.html, so check the type as well as the status.
	if (!response.ok || response.headers.get('content-type')?.includes('html')) {
		throw new Error(`${name} is missing. Run "make data" first.`)
	}
	return response
}

export const getJson = async <T>(name: string): Promise<T> => (await get(name)).json()
export const getHeights = async (name: string) => new Int16Array(await (await get(name)).arrayBuffer())
/** Decoded away from the main thread, with the stored values untouched. */
export const getImage = async (name: string) =>
	createImageBitmap(await (await get(name)).blob(), { colorSpaceConversion: 'none', premultiplyAlpha: 'none' })

/** Which tile holds each building, and its place in that tile's list. */
export class BuildingIndex {
	private readonly places = new Map<string, [key: string, number: number]>()
	private readonly lists = new Map<string, Promise<Feature[]>>()

	private constructor(private readonly data: { prefix: string; tiles: Record<string, string[]> }) {
		for (const [key, ids] of Object.entries(data.tiles)) ids.forEach((id, n) => this.places.set(data.prefix + id, [key, n]))
	}

	static async load() {
		return new BuildingIndex(await getJson('index.json'))
	}

	get keys() {
		return Object.keys(this.data.tiles)
	}

	has(key: string) {
		return key in this.data.tiles
	}

	id(key: string, number: number) {
		return this.data.prefix + this.data.tiles[key][number]
	}

	place(id: string) {
		return this.places.get(id)
	}

	features(key: string): Promise<Feature[]> {
		let list = this.lists.get(key)
		if (!list) {
			list = getJson<Feature[]>(`tiles/${key}/features.json`)
			this.lists.set(key, list)
			// A failed request may be tried again.
			list.catch(() => this.lists.delete(key))
		}
		return list
	}

	async feature(id: string): Promise<Feature | null> {
		const place = this.places.get(id)
		return place ? (await this.features(place[0]))[place[1]] : null
	}
}
