import * as THREE from 'three'
import { type Look, resolveLiveLook, solarPosition, watchLiveWeather } from './vendor/open-cambridge/live-weather.js'
import { precipitation } from './vendor/open-cambridge/precipitation.js'
import { liveSkyGLSL } from './vendor/open-cambridge/street-sky.js'

export const SKIES = { live: 'Live now', morning: 'Morning', noon: 'Midday', sunset: 'Sunset', night: 'Night' } as const
export type SkyName = keyof typeof SKIES

interface Palette {
	sun: string
	strength: number
	fill: number
	sky: string
	ground: string
	high: string
	low: string
	halo: string
	haze: string
	mist: number
}

// Colors from Open Cambridge viewer/lighting.js (MIT, see vendor/open-cambridge/LICENSE), strengths retuned.
const PALETTES: Record<Look['name'], Palette> = {
	day: { sun: '#fff1dc', strength: 3.0, fill: 0.85, sky: '#fbf6ec', ground: '#c4b6a2', high: '#4f8fd0', low: '#d3e2ec', halo: '#fff0d2', haze: '#cfdde8', mist: 0 },
	morning: { sun: '#ffdea9', strength: 3.2, fill: 0.8, sky: '#f0eee8', ground: '#b8a896', high: '#518bc0', low: '#ffecce', halo: '#ffdb97', haze: '#e0dcd6', mist: 0.1 },
	golden: { sun: '#ffb06a', strength: 3.3, fill: 0.7, sky: '#c1d6ff', ground: '#b5988a', high: '#506ba7', low: '#ffc3a4', halo: '#ffad53', haze: '#e3c3b2', mist: 0.2 },
	springAfterRain: { sun: '#fff3e4', strength: 2.2, fill: 1.15, sky: '#e6f0fa', ground: '#aeb0a6', high: '#8fb0d2', low: '#e3e7e6', halo: '#fff2da', haze: '#d5dde1', mist: 0.8 },
	rain: { sun: '#b9c6da', strength: 0.9, fill: 1.25, sky: '#b9c6dc', ground: '#8f8f98', high: '#6d7f97', low: '#b4bcc6', halo: '#8c8f98', haze: '#a4adb8', mist: 0.6 },
	blueHourEmber: { sun: '#ffb37c', strength: 0.7, fill: 1.0, sky: '#8a9ed0', ground: '#55525c', high: '#1e3465', low: '#c68c74', halo: '#ffbd88', haze: '#5c6b8d', mist: 0.55 },
}
const NIGHT = { high: '#101634', low: '#3d486d', haze: '#364063', fill: '#7787b4', ground: '#4a4660' }
const DOME_M = 3000

/** Sun positions for the fixed skies come from today's real path over Providence. */
function fixedLook(name: Exclude<SkyName, 'live'>): Look {
	const start = new Date()
	start.setUTCHours(5, 0, 0, 0)
	const day = Array.from({ length: 288 }, (_, i) => solarPosition(new Date(start.getTime() + i * 300_000)))
	const best = (score: (s: (typeof day)[number]) => number) => day.reduce((a, b) => (score(b) > score(a) ? b : a))
	const near = (elevation: number, rising: boolean) =>
		best((s) => -Math.abs(s.elevation - elevation) - (s.azimuth < 180 === rising ? 0 : 1000))
	const solar = {
		morning: () => near(12, true),
		noon: () => best((s) => s.elevation),
		sunset: () => near(4, false),
		night: () => best((s) => -s.elevation),
	}[name]()
	return { ...resolveLiveLook(solar), cloudBias: -0.12 }
}

/** The dome, sunlight, reflections, fog and falling weather. */
export class Sky {
	onStatus: (status: string) => void = () => {}
	readonly sun = new THREE.DirectionalLight()
	readonly night = { value: 0 }
	readonly wet = { value: 0 }
	readonly towardSun = new THREE.Vector3(0, 1, 0)
	private readonly fill = new THREE.HemisphereLight()
	private readonly fog = new THREE.FogExp2('#fff', 0)
	private readonly uniforms = {
		towardSun: { value: this.towardSun },
		towardMoon: { value: new THREE.Vector3(0, 1, 0) },
		high: { value: new THREE.Color() },
		low: { value: new THREE.Color() },
		halo: { value: new THREE.Color() },
		horizon: { value: this.fog.color },
		cloudBias: { value: 0 },
		nightFactor: this.night,
		mist: { value: 0 },
		dusk: { value: 0 },
		veil: { value: 0 },
		cloudShift: { value: new THREE.Vector2() },
		lite: { value: false },
	}
	private readonly dome = new THREE.Mesh(
		new THREE.SphereGeometry(DOME_M, 32, 24),
		new THREE.ShaderMaterial({
			uniforms: this.uniforms,
			side: THREE.BackSide,
			depthWrite: false,
			vertexShader: `varying vec3 ray;
				void main(){ ray = position; gl_Position = (projectionMatrix * modelViewMatrix * vec4(position,1.)).xyww; }`,
			fragmentShader: liveSkyGLSL,
		}),
	)
	private readonly pmrem: THREE.PMREMGenerator
	private reflections?: THREE.WebGLRenderTarget
	private drops?: ReturnType<typeof precipitation>
	private wind: [number, number] = [0, 0]
	private haze = 0
	private stop?: () => void

	constructor(
		private readonly scene: THREE.Scene,
		private readonly renderer: THREE.WebGLRenderer,
		lite: boolean,
		private readonly changed: () => void,
	) {
		this.uniforms.lite.value = lite
		this.dome.frustumCulled = false
		this.dome.renderOrder = 10
		this.dome.raycast = () => {}
		this.pmrem = new THREE.PMREMGenerator(renderer)
		scene.fog = this.fog
		scene.add(this.dome, this.fill, this.sun, this.sun.target)
	}

	/** Weather moves on its own, so the view must keep drawing. */
	get falling() {
		return !!this.drops
	}

	/** null shows the neutral light of the plain model. */
	set(name: SkyName | null) {
		this.stop?.()
		this.stop = undefined
		if (name === null) this.neutral()
		else if (name === 'live') {
			this.stop = watchLiveWeather((look, status) => {
				this.onStatus(status)
				this.apply(look)
			})
		} else {
			this.onStatus(`${SKIES[name]} on today’s date, clear sky`)
			this.apply(fixedLook(name))
		}
	}

	private neutral() {
		this.dome.visible = false
		this.scene.background = new THREE.Color('#e4e5e3')
		this.scene.environment = null
		this.fog.color.set('#e4e5e3')
		this.haze = 0.00012
		this.sun.color.set('#fff6e8')
		this.sun.intensity = 1.9
		this.fill.color.set('#f7f9ff')
		this.fill.groundColor.set('#b8b1a4')
		this.fill.intensity = 1.75
		this.towardSun.set(820, 700, 230).normalize()
		this.night.value = this.wet.value = 0
		this.fall(null)
		this.changed()
	}

	private apply(look: Look) {
		const p = PALETTES[look.name]
		const u = this.uniforms
		const night = look.nightFactor
		const blend = (from: string, to: string) => new THREE.Color(from).lerp(new THREE.Color(to), night)
		this.towardSun.fromArray(look.offset).normalize()
		if (look.moon) u.towardMoon.value.fromArray(look.moon).normalize()
		u.high.value.copy(blend(p.high, NIGHT.high))
		u.low.value.copy(blend(p.low, NIGHT.low))
		u.halo.value.set(p.halo)
		u.cloudBias.value = look.cloudBias
		u.mist.value = p.mist
		u.dusk.value = look.name === 'rain' ? 0.6 : 0
		u.veil.value = look.foggy ? 1 : 0.6 * THREE.MathUtils.smoothstep(look.cloudBias, 0.15, 0.48)
		this.night.value = night
		this.wet.value = look.precipitation === 'rain' ? 1 : 0
		this.fog.color.copy(blend(p.haze, NIGHT.haze))
		this.haze = look.foggy ? 0.0016 : look.precipitation ? 0.00062 : 0.00042

		// By night the same lamp stands in for the moon.
		const overcast = THREE.MathUtils.smoothstep(look.cloudBias, 0.08, 0.47)
		if (night > 0.5 && look.moon) this.towardSun.copy(u.towardMoon.value)
		this.sun.color.set(night > 0.5 ? '#a9bcec' : p.sun)
		this.sun.intensity = night > 0.5 ? 0.55 * (1 - 0.7 * overcast) : p.strength * (1 - 0.8 * overcast) * (1 - night)
		this.fill.color.copy(blend(p.sky, NIGHT.fill))
		this.fill.groundColor.copy(blend(p.ground, NIGHT.ground))
		this.fill.intensity = THREE.MathUtils.lerp(p.fill * (1 + 0.5 * overcast), 0.7, night)
		this.wind = look.wind
		this.dome.visible = true
		this.scene.background = null
		this.reflect()
		this.fall(look.precipitation)
		this.changed()
	}

	/** Bake the dome into the environment map that lights glass and water. */
	private reflect() {
		const bake = new THREE.Scene()
		const dome = new THREE.Mesh(this.dome.geometry, this.dome.material)
		dome.frustumCulled = false
		bake.add(dome)
		const next = this.pmrem.fromScene(bake, 0, 1, DOME_M * 2)
		this.reflections?.dispose()
		this.reflections = next
		this.scene.environment = next.texture
		this.scene.environmentIntensity = THREE.MathUtils.lerp(0.5, 0.8, this.night.value)
	}

	private fall(kind: 'rain' | 'snow' | null) {
		if (this.drops?.name === (kind ?? undefined)) return
		if (this.drops) {
			this.scene.remove(this.drops)
			this.drops.geometry.dispose()
			this.drops.material.dispose()
			this.drops = undefined
		}
		if (!kind) return
		this.drops = precipitation(kind, this.renderer.getPixelRatio())
		this.drops.raycast = () => {}
		this.scene.add(this.drops)
	}

	/** Keep the dome around the eye and move clouds and drops with the wind. */
	update(camera: THREE.Camera, dt: number, groundY: number) {
		this.dome.position.copy(camera.position)
		// Haze lies low, so a higher viewpoint sees farther across the city.
		this.fog.density = this.haze / (1 + Math.max(0, camera.position.y - groundY) / 160) ** 0.65
		this.uniforms.cloudShift.value.x += (this.wind[0] * dt) / 800
		this.uniforms.cloudShift.value.y += (this.wind[1] * dt) / 800
		if (!this.drops) return
		const u = this.drops.material.uniforms
		u.time.value += dt
		u.wind.value.fromArray(this.wind)
		// Open Cambridge's drops measure in feet.
		u.drift.value.x += this.wind[0] * dt * 3.28
		u.drift.value.y += this.wind[1] * dt * 3.28
		u.street.value.x = groundY * 3.28084
	}

	/** Shadows cover the given circle, so street views get finer ones. */
	aim(center: THREE.Vector3, reach: number) {
		const camera = this.sun.shadow.camera
		this.sun.target.position.copy(center)
		this.sun.position.copy(center).addScaledVector(this.towardSun, 1500)
		Object.assign(camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: 100, far: 3200 })
		camera.updateProjectionMatrix()
		this.sun.shadow.normalBias = reach / 1200
		this.renderer.shadowMap.needsUpdate = true
	}

	dispose() {
		this.stop?.()
		this.reflections?.dispose()
		this.pmrem.dispose()
	}
}
