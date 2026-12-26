import type { Areas } from './records'

export const THEMES = {
	year: 'Year built',
	use: 'Property use',
	zone: 'Zoning',
	neighborhood: 'Neighborhood',
	ward: 'Council ward',
	district: 'Historic district',
} as const
export type ThemeName = keyof typeof THEMES

export interface Theme {
	legend: { label: string; color: string; count: number }[]
	/** The color of a building, given its tile and place in the tile's list. */
	color: (key: string, n: number) => string
}

const NONE = '#d8d4ca'
const YEARS: [before: number, label: string, color: string][] = [
	[1850, 'Before 1850', '#5b1a4a'],
	[1900, '1850 to 1899', '#a0304f'],
	[1920, '1900 to 1919', '#dd6243'],
	[1946, '1920 to 1945', '#f0a94e'],
	[1980, '1946 to 1979', '#8fbf9a'],
	[Infinity, '1980 or later', '#2f7f93'],
]
const COLORS = ['#e8b84a', '#d9713c', '#8e5aa8', '#c0416b', '#5f9e4f', '#d13f34', '#7a6a58', '#3f7fbf', '#a9c27a', '#3aa39a', '#24557a']

/** Hues far apart for neighbors in the list, in three shades, because no fixed palette has 25 clear colors. */
const spread = (i: number) => `hsl(${Math.round((i * 137.5) % 360)}, ${[62, 48, 70][i % 3]}%, ${[62, 46, 38][i % 3]}%)`

export function makeTheme(name: ThemeName, areas: Areas): Theme {
	let labels: string[]
	let group = (value: number) => value
	let missing = 'Not in one'
	let colors: string[]
	if (name === 'year') {
		labels = YEARS.map(([, label]) => label)
		colors = YEARS.map(([, , color]) => color)
		group = (year) => (year ? YEARS.findIndex(([before]) => year < before) : -1)
		missing = 'Unknown'
	} else if (name === 'zone') {
		// One color for each kind of district. The card gives the exact code.
		labels = [...new Set(areas.zone.map(([, kind]) => kind))].sort()
		colors = COLORS
		group = (i) => (i < 0 ? -1 : labels.indexOf(areas.zone[i][1]))
		missing = 'Unknown'
	} else if (name === 'use') {
		labels = areas.use
		colors = COLORS
		missing = 'Unknown'
	} else {
		labels = areas[name].map((v) => (name === 'ward' ? `Ward ${v}` : `${v}`))
		colors = labels.map((_, i) => spread(i))
	}
	const counts = new Array(labels.length + 1).fill(0)
	for (const tile of Object.values(areas.tiles)) for (const value of tile[name]) counts[group(value) + 1]++
	const legend = labels.map((label, i) => ({ label, color: colors[i], count: counts[i + 1] }))
	if (counts[0]) legend.push({ label: missing, color: NONE, count: counts[0] })
	return { legend, color: (key, n) => colors[group(areas.tiles[key][name][n])] ?? NONE }
}
