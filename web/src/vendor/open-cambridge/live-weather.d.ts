export interface Weather {
	source: string
	reportedAt: number
	temperatureF: number | null
	summary: string
	wet: boolean
	overcast: boolean
	cloudCover: number | null
	precipitation: 'rain' | 'snow' | null
	wind: [number, number]
}
export interface Solar {
	elevation: number
	azimuth: number
	offset?: number[]
}
export interface Look {
	name: 'day' | 'morning' | 'golden' | 'rain' | 'blueHourEmber' | 'springAfterRain'
	offset: number[]
	nightFactor: number
	cloudBias: number
	moon: number[] | null
	foggy: boolean
	wind: [number, number]
	precipitation: 'rain' | 'snow' | null
}
export function solarPosition(date: Date): Solar
export function resolveLiveLook(solar: Solar, weather?: Weather | null): Look
export function watchLiveWeather(update: (look: Look, status: string, source?: string) => void): () => void
