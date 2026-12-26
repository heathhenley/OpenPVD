import { type BuildingIndex, type Feature, getJson } from './data'

/** One property from the assessor's records. Fields the city leaves blank are absent. */
export interface Lot {
	address?: string
	use?: string
	year?: number
	floors?: number
	units?: number
	area_ft2?: number
	value?: number
	card?: string
}

export type Stop = [id: string, name: string, x: number, z: number, routes: string[]]
export type Place = [id: string, name: string, kind: string, x: number, z: number, building: string | null, top: number | null]

export type AreaKind = 'neighborhood' | 'ward' | 'zone' | 'district'

/** Each building's areas and main facts, as positions in the lists of names. -1 means none, and year 0 unknown. */
export interface Areas {
	use: string[]
	neighborhood: string[]
	ward: number[]
	zone: [code: string, name: string][]
	district: string[]
	tiles: Record<string, Record<AreaKind | 'use' | 'year', number[]>>
}

export interface BuildingRecords {
	lots: Lot[]
	/** A garage or other smaller building, which the lot's record does not describe. */
	minor: boolean
	neighborhood?: string
	ward?: number
	zone?: [code: string, name: string]
	district?: string
	stop: { name: string; routes: string[]; meters: number }
	places: Place[]
}

const files = new Map<string, Promise<unknown>>()

/** Fetched when first needed, then kept. A failed request may be tried again. */
function once<T>(name: string): Promise<T> {
	let file = files.get(name)
	if (!file) {
		file = getJson<T>(name)
		files.set(name, file)
		file.catch(() => files.delete(name))
	}
	return file as Promise<T>
}

export const getAreas = () => once<Areas>('areas.json')
export const getStops = () => once<Stop[]>('stops.json')
export const getPlaces = () => once<Place[]>('places.json')

export async function getRecords(index: BuildingIndex, feature: Feature): Promise<BuildingRecords> {
	const [key, n] = index.place(feature.id)!
	const [areas, stops, places, tile] = await Promise.all([
		getAreas(),
		getStops(),
		getPlaces(),
		once<{ lots: Lot[]; of: number[][]; minor: number[] }>(`tiles/${key}/lots.json`),
	])
	const [low, high] = feature.bounds
	const away = ([, , x, z]: Stop) => Math.hypot(Math.max(low[0] - x, x - high[0], 0), Math.max(low[2] - z, z - high[2], 0))
	const nearest = stops.reduce((a, b) => (away(b) < away(a) ? b : a))
	const of = areas.tiles[key]
	return {
		lots: tile.of[n].map((i) => tile.lots[i]),
		minor: tile.minor.includes(n),
		neighborhood: areas.neighborhood[of.neighborhood[n]],
		ward: areas.ward[of.ward[n]],
		zone: areas.zone[of.zone[n]],
		district: areas.district[of.district[n]],
		stop: { name: nearest[1], routes: nearest[4], meters: away(nearest) },
		places: places.filter((p) => p[5] === feature.id),
	}
}
