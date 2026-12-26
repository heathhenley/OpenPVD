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
	study: { side_m: number; ground_local_m: [number, number, number, number] }
	sources: { id: string; role: string; title: string; vintage: string; page: string; credit: string; terms: string }[]
	assets: Record<string, { path: string; bytes?: number }>
	counts: { buildings: number; native_mesh: number; extrusion: number; outline_only: number; comparable: number }
	terrain: { step_m: number; columns: number; rows: number }
	camera: { position: Vec3; target: Vec3 }
	walk: { start: [number, number]; look_at: [number, number] }
}

export const DATA_URL = `${import.meta.env.BASE_URL}data/downtown/`

export async function getJson<T>(name: string): Promise<T> {
	const response = await fetch(DATA_URL + name)
	// Vite answers unknown paths with index.html, so check the type as well as the status.
	if (!response.ok || !response.headers.get('content-type')?.includes('json')) {
		throw new Error(`${name} is missing. Run "make data" first.`)
	}
	return response.json()
}

export async function loadData(): Promise<{ manifest: Manifest; features: Map<string, Feature> }> {
	const [manifest, list] = await Promise.all([
		getJson<Manifest>('manifest.json'),
		getJson<{ features: Feature[] }>('features.json'),
	])
	return { manifest, features: new Map(list.features.map((f) => [f.id, f])) }
}
