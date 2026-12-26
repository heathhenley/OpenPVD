import * as THREE from 'three'
import { DATA_URL, type Facade, type Manifest } from './data'
import { facadeCanvas } from './vendor/open-cambridge/facades.js'

const TILE = { width: 384, height: 512 }
const SHOP_LAYERS = 4 // three window bays, then a door
const HIGHLIGHT = '#f4511e'

type Uniforms = Record<string, THREE.IUniform>

/** Add code to a standard material at named points of three's shader. */
function patch(
	material: THREE.MeshStandardMaterial,
	key: string,
	uniforms: Uniforms,
	head: { vertex: string; fragment: string },
	at: Partial<Record<'vertex' | 'color' | 'roughness' | 'metalness' | 'normal' | 'emissive', string>>,
) {
	material.customProgramCacheKey = () => key
	material.onBeforeCompile = (shader) => {
		Object.assign(shader.uniforms, uniforms)
		const after = (source: string, chunk: string, code = '') => source.replace(chunk, `${chunk}\n${code}`)
		shader.vertexShader = head.vertex + after(shader.vertexShader, '#include <begin_vertex>', at.vertex)
		let f = `${head.fragment}\n${shader.fragmentShader}`
		f = after(f, '#include <map_fragment>', at.color)
		f = after(f, '#include <roughnessmap_fragment>', at.roughness)
		f = after(f, '#include <metalnessmap_fragment>', at.metalness)
		f = after(f, '#include <normal_fragment_maps>', at.normal)
		shader.fragmentShader = after(f, '#include <emissivemap_fragment>', at.emissive)
	}
	return material
}

// The aerial photo comes in four tiles. Gradients are taken before the tile is chosen, so seams stay invisible.
const AERIAL = `
	uniform sampler2D uAerial[4];
	vec3 aerialRaw(vec2 uv){
		vec2 t = clamp(uv, 0., .99999) * 2., f = fract(t), dx = dFdx(uv) * 2., dy = dFdy(uv) * 2.;
		if (t.y < 1.) return t.x < 1. ? textureGrad(uAerial[0], f, dx, dy).rgb : textureGrad(uAerial[1], f, dx, dy).rgb;
		return t.x < 1. ? textureGrad(uAerial[2], f, dx, dy).rgb : textureGrad(uAerial[3], f, dx, dy).rgb;
	}
	// The photo was exposed for people looking down, so tone it down to an ordinary surface color.
	vec3 aerial(vec2 uv){ return aerialRaw(uv) * .82; }
	float luma(vec3 c){ return dot(c, vec3(.2126, .7152, .0722)); }
	float hash(vec2 p){ vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
`

const loadImage = async (file: string) => {
	const image = new Image()
	image.src = DATA_URL + file
	await image.decode()
	return image
}

function imageTexture(image: TexImageSource, colorSpace: THREE.ColorSpace, anisotropy: number) {
	const texture = new THREE.Texture(image as HTMLImageElement)
	texture.colorSpace = colorSpace
	texture.flipY = false // rows run north to south, like Z
	texture.anisotropy = anisotropy
	texture.needsUpdate = true
	return texture
}

/** Tiling speckle: fine grit in red, blotches in green. */
function grainTexture() {
	const size = 256
	const data = new Uint8Array(size * size * 4)
	let seed = 7
	const random = () => {
		seed = (seed * 1664525 + 1013904223) >>> 0
		return seed / 2 ** 32
	}
	const coarse = Array.from({ length: 16 * 16 }, random)
	const smooth = (t: number) => t * t * (3 - 2 * t)
	for (let y = 0; y < size; y++) {
		for (let x = 0; x < size; x++) {
			const [i, j] = [Math.floor(y / 16), Math.floor(x / 16)]
			const [v, u] = [smooth((y % 16) / 16), smooth((x % 16) / 16)]
			const at = (a: number, b: number) => coarse[(a % 16) * 16 + (b % 16)]
			const top = at(i, j) * (1 - u) + at(i, j + 1) * u
			const low = at(i + 1, j) * (1 - u) + at(i + 1, j + 1) * u
			data.set([random() * 255, (top * (1 - v) + low * v) * 255, 0, 255], (y * size + x) * 4)
		}
	}
	const texture = new THREE.DataTexture(data, size, size)
	texture.wrapS = texture.wrapT = THREE.RepeatWrapping
	texture.magFilter = THREE.LinearFilter
	texture.minFilter = THREE.LinearMipmapLinearFilter
	texture.generateMipmaps = true
	texture.needsUpdate = true
	return texture
}

/** One storefront bay, painted like Open Cambridge's tiles: glass is stored at half alpha. */
function shopCanvas(kind: number) {
	const canvas = document.createElement('canvas')
	canvas.width = TILE.width
	canvas.height = TILE.height
	const c = canvas.getContext('2d', { willReadFrequently: true })!
	const box = (x: number, y: number, w: number, h: number, fill: string | CanvasGradient) => {
		c.fillStyle = fill
		c.fillRect(x, y, w, h)
	}
	const shade = (y: number, h: number, a: string, b: string) => {
		const g = c.createLinearGradient(0, y, 0, y + h)
		g.addColorStop(0, a)
		g.addColorStop(1, b)
		return g
	}
	const frame = ['#2c2f2e', '#3a2f28', '#26343a', '#2c2f2e'][kind]
	box(0, 0, 384, 512, '#8b857a')
	box(0, 0, 384, 22, shade(0, 22, '#c4bdae', '#8f897d'))
	// The sign band is pure gray, so the shader can color it for each shop.
	box(0, 30, 384, 70, shade(30, 70, '#8a8a8a', '#787878'))
	box(0, 100, 384, 10, 'rgb(0 0 0 / 55%)')
	box(0, 108, 384, 404, frame)
	const glass: [number, number, number, number][] = []
	const pane = (x: number, y: number, w: number, h: number) => {
		box(x, y, w, h, shade(y, h, '#59646a', '#262a2b'))
		// A dim room: ceiling lamps, then shelves toward the back.
		if (h > 100) {
			for (let i = 0; i < 4; i++) box(x + ((i + 0.3) * w) / 4, y + 26 + (i % 2) * 8, w / 12, 3, '#d8c9a4')
			box(x, y + h * 0.62, w, h * 0.38, 'rgb(24 22 20 / 60%)')
			for (let i = 0; i < w / 14; i++) {
				const height = 10 + ((i * 61 + kind * 29) % 26)
				box(x + i * 14, y + h * 0.62 - height + 14, 11, height, `rgb(${70 + ((i * 47) % 40)} ${64 + ((i * 31) % 30)} ${56 + ((i * 23) % 26)} / 55%)`)
			}
		}
		box(x, y, w, Math.min(18, h), 'rgb(0 0 0 / 35%)')
		glass.push([x, y, w, h])
	}
	if (kind === SHOP_LAYERS - 1) {
		pane(22, 122, 340, 58)
		pane(22, 192, 84, 250)
		pane(278, 192, 84, 250)
		box(118, 188, 148, 324, '#1d2021')
		pane(136, 206, 112, 250)
		box(232, 320, 8, 62, '#c9b98a')
		box(22, 446, 84, 66, frame)
		box(278, 446, 84, 66, frame)
	} else {
		pane(14, 122, 356, 58)
		if (kind === 1) {
			pane(14, 192, 172, 244)
			pane(198, 192, 172, 244)
		} else pane(14, 192, 356, 244)
		box(10, 444, 364, 68, shade(444, 68, '#5c574e', '#38352f'))
		box(24, 456, 336, 42, 'rgb(0 0 0 / 18%)')
	}
	box(0, 108, 7, 404, '#6f6a60')
	box(377, 108, 7, 404, '#6f6a60')
	for (const [x, y, w, h] of glass) {
		const image = c.getImageData(x, y, w, h)
		for (let i = 3; i < image.data.length; i += 4) image.data[i] = 128
		c.putImageData(image, x, y)
	}
	return canvas
}

const linear = (v: number) => (v / 255) ** 2.2

export interface Lights {
	night: THREE.IUniform<number>
	wet: THREE.IUniform<number>
}

/** Every surface of the realistic view. Materials share textures, so buildings with one look share one material. */
export class Materials {
	readonly ground: THREE.MeshStandardMaterial
	readonly deck: THREE.MeshStandardMaterial
	readonly water: THREE.MeshStandardMaterial
	readonly banks: THREE.MeshStandardMaterial
	private readonly plainGround = { value: 0 }
	private readonly time = { value: 0 }
	private readonly tiles: { value: THREE.Texture[] }
	private readonly walls: THREE.DataArrayTexture
	private readonly layers = new Map<string, number>()
	private readonly averages = new Map<string, THREE.Vector3>()
	private readonly facades = new Map<string, THREE.MeshStandardMaterial>()

	private constructor(
		manifest: Manifest,
		looks: Facade[],
		aerials: HTMLImageElement[],
		streets: HTMLImageElement,
		markings: HTMLImageElement,
		private readonly anisotropy: number,
		lite: boolean,
		private readonly lights: Lights,
	) {
		this.tiles = { value: aerials.map((i) => imageTexture(i, THREE.SRGBColorSpace, anisotropy)) }
		this.walls = this.paintWalls(looks, lite ? 2 : 1)
		const grain = { value: grainTexture() }
		const [west, north, east, south] = manifest.study.ground_local_m
		const shared: Uniforms = {
			uAerial: this.tiles,
			uGrain: grain,
			uStreets: { value: imageTexture(streets, THREE.NoColorSpace, anisotropy) },
			uMarkings: { value: imageTexture(markings, THREE.NoColorSpace, anisotropy) },
			uArea: { value: new THREE.Vector4(west, north, east - west, south - north) },
			uPlain: this.plainGround,
			uWet: lights.wet,
			uNight: lights.night,
			uTime: this.time,
		}
		this.ground = this.groundMaterial(shared, true)
		this.deck = this.groundMaterial(shared, false)
		this.water = this.waterMaterial(shared)
		this.banks = this.bankMaterial(shared)
	}

	static async load(manifest: Manifest, looks: Facade[], renderer: THREE.WebGLRenderer, lite: boolean, lights: Lights) {
		const aerial = (name: string) => Promise.all([0, 1, 2, 3].map((i) => loadImage(`${name}-${i}.jpg`)))
		const [aerials, streets, markings] = await Promise.all([
			aerial('aerial-lite'),
			loadImage('streets.png'),
			loadImage('markings.png'),
		])
		const anisotropy = Math.min(lite ? 4 : 8, renderer.capabilities.getMaxAnisotropy())
		const materials = new Materials(manifest, looks, aerials, streets, markings, anisotropy, lite, lights)
		return { materials, sharpen: lite ? async () => {} : async () => materials.replaceAerial(await aerial('aerial')) }
	}

	private replaceAerial(images: HTMLImageElement[]) {
		for (const old of this.tiles.value) old.dispose()
		this.tiles.value = images.map((i) => imageTexture(i, THREE.SRGBColorSpace, this.anisotropy))
	}

	/** Pack the wall tiles in use into one array texture: window and blank for each look, then storefronts. */
	private paintWalls(looks: Facade[], shrink: number) {
		const width = TILE.width / shrink
		const height = TILE.height / shrink
		const scratch = document.createElement('canvas')
		scratch.width = width
		scratch.height = height
		const context = scratch.getContext('2d', { willReadFrequently: true })!
		const painted: Uint8ClampedArray[] = []
		const add = (canvas: HTMLCanvasElement) => {
			// Glass is half transparent, so copy it instead of blending.
			context.globalCompositeOperation = 'copy'
			context.drawImage(canvas, 0, 0, width, height)
			painted.push(context.getImageData(0, 0, width, height).data)
		}
		for (let i = 0; i < SHOP_LAYERS; i++) add(shopCanvas(i))
		for (const { material, tone } of looks) {
			const key = `${material}${tone}`
			if (this.layers.has(key)) continue
			this.layers.set(key, painted.length)
			add(facadeCanvas(material, tone))
			add(facadeCanvas(material, tone, true))
			const wall = painted.at(-1)!
			const sum = [0, 0, 0]
			for (let i = 0; i < wall.length; i += 4) for (let k = 0; k < 3; k++) sum[k] += linear(wall[i + k])
			this.averages.set(key, new THREE.Vector3(...sum.map((v) => v / (wall.length / 4))))
		}
		const data = new Uint8Array(width * height * 4 * painted.length)
		painted.forEach((pixels, layer) => {
			for (let y = 0; y < height; y++) {
				// Canvas rows run down; wall coordinates run up.
				const row = pixels.subarray((height - 1 - y) * width * 4, (height - y) * width * 4)
				data.set(row, (layer * height + y) * width * 4)
			}
		})
		const texture = new THREE.DataArrayTexture(data, width, height, painted.length)
		texture.colorSpace = THREE.SRGBColorSpace
		texture.wrapS = texture.wrapT = THREE.RepeatWrapping
		texture.magFilter = THREE.LinearFilter
		texture.minFilter = THREE.LinearMipmapLinearFilter
		texture.generateMipmaps = true
		texture.anisotropy = this.anisotropy
		texture.needsUpdate = true
		return texture
	}

	facade(look: Facade, selected: boolean): THREE.MeshStandardMaterial {
		const key = `${look.material}${look.tone}${look.color}${look.shops}${selected}`
		const existing = this.facades.get(key)
		if (existing) return existing
		const tile = `${look.material}${look.tone}`
		const tint = new THREE.Vector3(1, 1, 1)
		if (look.color) {
			const target = new THREE.Color(look.color)
			tint.set(target.r, target.g, target.b).divide(this.averages.get(tile)!).clampScalar(0.45, 2.4)
		}
		const material = new THREE.MeshStandardMaterial({ side: THREE.DoubleSide })
		patch(
			material,
			'facade',
			{
				uAerial: this.tiles,
				uWalls: { value: this.walls },
				uLayer: { value: this.layers.get(tile)! },
				uTint: { value: tint },
				uAverage: { value: this.averages.get(tile)!.dot(new THREE.Vector3(0.2126, 0.7152, 0.0722)) },
				uShops: { value: look.shops ? 1 : 0 },
				uGlassWall: { value: look.material === 'glass' ? 1 : 0 },
				uPick: { value: selected ? 0.55 : 0 },
				uPickColor: { value: new THREE.Color(HIGHLIGHT) },
				uNight: this.lights.night,
			},
			{
				vertex: 'attribute vec2 uv1; varying vec2 vBay; varying vec2 vInfo;\n',
				fragment: `${AERIAL}
					precision highp sampler2DArray;
					uniform sampler2DArray uWalls;
					uniform float uAverage, uLayer, uShops, uGlassWall, uPick, uNight;
					uniform vec3 uTint, uPickColor;
					varying vec2 vBay, vInfo;
					float glassy = 0., lamp = 0.;`,
			},
			{
				vertex: 'vBay = uv; vInfo = uv1;',
				color: `
					vec2 bayStep = fwidth(vBay);
					if (vInfo.y < .5) {
						diffuseColor.rgb = aerial(vBay);
					} else {
						vec2 cell = floor(vBay);
						// Windows only where a whole story fits under the roof line, and not below the base.
						bool open = vInfo.y < 1.5 && cell.y + 1. < vInfo.x + .12 && vBay.y > 0.;
						bool shop = uShops > .5 && open && cell.y < .5;
						float shopId = hash(vec2(floor(cell.x / 3.), floor(vInfo.x * 7.)));
						float layer = shop ? (mod(cell.x, 3.) == 1. ? 3. : floor(shopId * 2.99)) : uLayer + (open ? 0. : 1.);
						vec4 wall = texture(uWalls, vec3(vBay, layer));
						glassy = clamp((1. - wall.a) * 2., 0., 1.);
						// Tint the wall, not the glass or the brighter trim around it.
						float trim = smoothstep(1.7, 2.6, luma(wall.rgb) / uAverage);
						vec3 tint = mix(uTint, vec3(1.), max(glassy, trim));
						if (shop) {
							float band = step(.805, fract(vBay.y)) * step(fract(vBay.y), .942);
							float pick = fract(shopId * 41.) * 6.;
							vec3 ink = pick < 1. ? vec3(.10, .22, .15) : pick < 2. ? vec3(.09, .14, .26) : pick < 3. ? vec3(.33, .07, .08)
								: pick < 4. ? vec3(.10) : pick < 5. ? vec3(1.9, 1.75, 1.45) : vec3(.34, .24, .15);
							tint = mix(vec3(1.), ink, band);
						}
						diffuseColor.rgb = wall.rgb * tint;
						// Far away the windows blur together, so the lamps average out too.
						float far = smoothstep(.3, .9, max(bayStep.x, bayStep.y));
						float roll = hash(cell + floor(vInfo.x * 31.));
						lamp = glassy * mix(step(shop ? .25 : .62, roll) * (.45 + .55 * fract(roll * 57.)), .2, far);
					}
					diffuseColor.a = 1.;
					diffuseColor.rgb = mix(diffuseColor.rgb, uPickColor, uPick);`,
				roughness: 'roughnessFactor = mix(.92, .09, glassy);',
				metalness: 'metalnessFactor = glassy * mix(.35, .6, uGlassWall);',
				emissive: 'totalEmissiveRadiance += vec3(1., .66, .34) * lamp * uNight * (.12 + 2.3 * luma(diffuseColor.rgb));',
			},
		)
		this.facades.set(key, material)
		return material
	}

	private groundMaterial(shared: Uniforms, cut: boolean) {
		const material = new THREE.MeshStandardMaterial({ polygonOffset: true, polygonOffsetFactor: cut ? 1 : -1, polygonOffsetUnits: cut ? 1 : -1 })
		return patch(
			material,
			`ground${cut}`,
			shared,
			{
				vertex: 'varying vec3 vAt;\n',
				fragment: `${AERIAL}
					uniform sampler2D uStreets, uMarkings, uGrain;
					uniform vec4 uArea;
					uniform float uPlain, uWet, uNight;
					float pool = 0.;
					varying vec3 vAt;
					float shine = 0.;
					`,
			},
			{
				vertex: 'vAt = (modelMatrix * vec4(transformed, 1.)).xyz;',
				color: `
					vec2 map = (vAt.xz - uArea.xy) / uArea.zw;
					vec3 street = texture2D(uStreets, map).rgb;
					pool = street.b * (1. - uPlain);
					vec3 photo = aerial(map);
					float footprint = max(length(dFdx(vAt.xz)), length(dFdy(vAt.xz)));
					${cut ? 'if (street.g > .5) discard;' : ''}
					float d = street.r * 16. - 8.; // meters outside the curb
					if (uPlain > .5) {
						diffuseColor.rgb = mix(vec3(.553, .533, .479), vec3(.730, .701, .631), smoothstep(-.3, .3, d));
					} else {
						float close = 1. - smoothstep(28., 120., distance(vAt, cameraPosition));
						diffuseColor.rgb = photo;
						if (close > 0.) {
						vec2 grit = texture2D(uGrain, vAt.xz * .9).rg;
						float blotch = texture2D(uGrain, vAt.xz * .043).g;
						float grit2 = texture2D(uGrain, vAt.zx * .13).r;
						vec3 asphalt = vec3(.118, .115, .11) * (.55 + .4 * blotch + .3 * grit.r + .3 * grit2);

						// Crosswalks at every crossing and a double line on two-way streets.
						vec3 marks = texture2D(uMarkings, map).rgb;
						float center = marks.r * 16. - 8., crossing = marks.g * 8.;
						float soft = .02 + footprint;
						float bars = 1. - smoothstep(.3 - soft, .3 + soft, abs(fract(center / 1.2) - .5) * 1.2);
						bars *= smoothstep(1. - soft, 1. + soft, crossing) * (1. - smoothstep(3.4 - soft, 3.4 + soft, crossing));
						float twin = (1. - smoothstep(.05, .05 + soft, abs(abs(center) - .13))) * step(.5, marks.b) * smoothstep(5.4, 5.6, crossing);
						float road = 1. - smoothstep(-.5, -.35, d), wear = .55 + .45 * smoothstep(.25, .6, grit2 * .5 + blotch * .5);
						asphalt = mix(asphalt, vec3(.60, .59, .56), bars * road * wear);
						asphalt = mix(asphalt, vec3(.58, .42, .09), twin * road * wear);
						asphalt *= 1. - .35 * smoothstep(-.55, -.05, d); // gutter

						// Slabs follow the downtown street grid, which is turned 46 degrees.
						vec2 slab = mat2(.695, -.719, .719, .695) * vAt.xz / 1.5;
						vec2 joint = abs(fract(slab) - .5);
						float line = smoothstep(.484, .494, max(joint.x, joint.y)) * (1. - smoothstep(.01, .05, footprint));
						vec3 concrete = vec3(.37, .345, .305) * (.82 + .2 * blotch + .2 * grit.r) * (.93 + .12 * hash(floor(slab)));
						concrete *= 1. - .45 * line;
						vec3 curb = vec3(.44, .43, .41) * (.75 + .4 * grit.r);
						concrete = mix(curb, concrete, smoothstep(.16, .2, d));

						vec3 made = mix(asphalt, concrete, smoothstep(-.03, .03, d));
						// Past the sidewalk the photo carries on, with grit so it does not look smeared.
						vec3 beyond = photo * (1. + (grit.r - .5) * .5 * close);
						diffuseColor.rgb = mix(photo, mix(made, beyond, smoothstep(4.6, 5.2, d)), close);
						shine = close * (1. - smoothstep(-.2, 3.4, d) * .5) * uWet * (.75 + .25 * smoothstep(.3, .7, blotch * .6 + grit2 * .4));
						}
						diffuseColor.rgb *= 1. - .42 * uWet;
					}`,
				roughness: 'roughnessFactor = mix(.95, .42, shine);',
				emissive: 'totalEmissiveRadiance += diffuseColor.rgb * vec3(1., .72, .42) * pool * uNight * 1.5;',
			},
		)
	}

	private waterMaterial(shared: Uniforms) {
		return patch(
			new THREE.MeshStandardMaterial({ color: '#1b2826' }),
			'water',
			shared,
			{
				vertex: 'varying vec3 vAt;\n',
				fragment: 'uniform sampler2D uGrain; uniform float uTime; varying vec3 vAt;\n',
			},
			{
				vertex: 'vAt = (modelMatrix * vec4(transformed, 1.)).xyz;',
				roughness: 'roughnessFactor = .07;',
				normal: `
					vec2 w = vAt.xz;
					float calm = 1. / (1. + distance(vAt, cameraPosition) * .004);
					vec2 ripple = texture2D(uGrain, w * .05 + vec2(uTime * .011, uTime * .007)).gg - texture2D(uGrain, w * .05 + vec2(.02 + uTime * .011, uTime * .007)).gg;
					ripple.y = texture2D(uGrain, w.yx * .061 - uTime * .009).g - .5;
					normal = normalize((viewMatrix * vec4(ripple.x * .8 * calm, 1., ripple.y * .16 * calm, 0.)).xyz);`,
			},
		)
	}

	private bankMaterial(shared: Uniforms) {
		return patch(
			new THREE.MeshStandardMaterial({ roughness: 0.95, side: THREE.DoubleSide }),
			'banks',
			shared,
			{ vertex: 'varying vec3 vAt;\n', fragment: `${AERIAL} uniform sampler2D uGrain; varying vec3 vAt;\n` },
			{
				vertex: 'vAt = (modelMatrix * vec4(transformed, 1.)).xyz;',
				color: `
					float row = floor(vAt.y / .6);
					vec2 stone = vec2((vAt.x + vAt.z) / 1.5 + .5 * mod(row, 2.), vAt.y / .6);
					vec2 seam = abs(fract(stone) - .5);
					float grit = texture2D(uGrain, vec2(vAt.x + vAt.z, vAt.y) * .7).r;
					diffuseColor.rgb = vec3(.33, .315, .285) * (.75 + .3 * hash(floor(stone)) + .25 * grit);
					diffuseColor.rgb *= 1. - .5 * max(smoothstep(.47, .49, seam.x), smoothstep(.45, .48, seam.y));
					diffuseColor.rgb *= mix(.5, 1., smoothstep(.1, 1., vAt.y)); // tide line`,
			},
		)
	}

	/** The glowing head of a street lamp. */
	lampHead(): THREE.MeshStandardMaterial {
		return patch(
			new THREE.MeshStandardMaterial({ color: '#d8d2c0', roughness: 0.4 }),
			'lamp',
			{ uNight: this.lights.night },
			{ vertex: '', fragment: 'uniform float uNight;' },
			{ emissive: 'totalEmissiveRadiance += vec3(1., .82, .56) * uNight * 1.3;' },
		)
	}

	setPlain(plain: boolean) {
		this.plainGround.value = plain ? 1 : 0
	}

	tick(dt: number) {
		this.time.value += dt
	}
}
