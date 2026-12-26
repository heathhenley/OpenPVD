// Adapted from Open Cambridge viewer/rain.js: meters instead of feet in the scene, and more drops.
import * as T from "three";

// One static buffer. Wrap the world-space field around the eye, so moving down
// the street gives parallax without streaming positions from the CPU.
export function precipitation(kind, pixelRatio = 1) {
  const snow = kind === "snow";
  const seeds = new Float32Array(6000 * 3);
  for (let i = 0; i < seeds.length; i++) seeds[i] = Math.random();
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position", new T.BufferAttribute(seeds, 3));
  const material = new T.ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: {
      time: { value: 0 }, drift: { value: new T.Vector2() }, snow: { value: snow },
      pixelRatio: { value: pixelRatio }, wind: { value: new T.Vector2() },
      // Street under the eye: elevation, then rise per foot toward the east and north.
      street: { value: new T.Vector3() },
    },
    vertexShader: `
      #define BOX 46.
      #define FEET 3.28084
      uniform float time, pixelRatio;
      uniform vec2 drift, wind;
      uniform vec3 street;
      uniform bool snow;
      varying float opacity;
      varying vec2 streak;
      void main(){
        vec3 eye = cameraPosition * FEET;
        float seed = fract(position.x*37. + position.z*19.);
        vec3 p = position * BOX;
        p.xz += drift;
        float speed = (snow ? 3.2 : 29.) * (.75 + .5*seed);
        p.y -= time * speed;
        streak = vec2(0.,1.);
        if (snow) {
          float phase = time * (1.1 + .6*seed) + position.y*63.;
          vec2 sway = wind / max(4.,length(wind));
          p.xz += vec2(.42*sin(phase),.32*cos(phase)) + .66*sway*sin(.78*phase);
        } else {
          vec3 fall = mat3(viewMatrix) * vec3(wind.x,-speed,wind.y);
          if (length(fall.xy) > 1.) streak = normalize(vec2(fall.x,-fall.y));
        }
        p = mod(p - eye + BOX/2.,BOX) - BOX/2.;
        float dist = length(p);
        opacity = smoothstep(1.,4.,dist) * (1.-smoothstep(12.,23.,dist));
        float ground = street.x + street.y*p.x - street.z*p.z;
        opacity *= smoothstep(0.,1.,p.y + eye.y - ground) * (.74 + .26*seed);
        gl_Position = projectionMatrix * vec4(mat3(viewMatrix)*p/FEET,1.);
        // Clamp in CSS pixels before scaling to the drawing buffer.
        float size = snow ? clamp((73. + 38.*seed)/max(dist,1.),3.,11.)
                          : clamp(248./max(dist,1.),9.,26.);
        gl_PointSize = size * pixelRatio;
      }`,
    fragmentShader: `
      uniform bool snow;
      varying float opacity;
      varying vec2 streak;
      void main(){
        vec2 p = gl_PointCoord - .5;
        if (snow) {
          float flake = 1. - smoothstep(.065,.5,length(p));
          gl_FragColor = vec4(1.,.965,.89,.86*flake*opacity);
        } else {
          float across = abs(dot(p,vec2(streak.y,-streak.x)));
          float along = dot(p,streak);
          float line = (1.-smoothstep(.012,.065,across)) * smoothstep(-.5,.20,along);
          gl_FragColor = vec4(.62,.77,.94,.7*line*(1.-smoothstep(.32,.5,along))*opacity);
        }
        #include <colorspace_fragment>
      }`,
  });
  const drops = new T.Points(geometry, material);
  drops.frustumCulled = false;
  drops.renderOrder = 10;
  drops.name = kind;
  return drops;
}
