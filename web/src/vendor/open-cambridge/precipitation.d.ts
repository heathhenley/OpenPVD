import type { Points, ShaderMaterial, BufferGeometry } from 'three'
export function precipitation(kind: 'rain' | 'snow', pixelRatio?: number): Points<BufferGeometry, ShaderMaterial>
