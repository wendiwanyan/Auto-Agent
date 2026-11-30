/**
 * 天空之城的"天"和"岩"（skycity.js）：scene.js 和 world/ 模块共用的造景零件。
 *
 *   createSky(scene, camera, track)          → sky      按视线方向画的天穹：渐变、太阳、月亮、星星、高云、地平线上的积云墙
 *   createCloudSea(scene, track)             → sea      脚下的云海：三层带视差的云毯，跟着镜头目标走，噪声用世界坐标所以不会滑
 *   rockGeometry(rect, opts)                 → geometry 浮空岛的岩底：从地台边缘收向下方的倒锥岩体，带岩层颜色（顶点色，平面着色）
 *   rootsGeometry(rect, opts)                → geometry 岩底垂下来的树根和藤蔓
 *   createWaterfalls(scene, track)           → falls    从岛沿落进云海的瀑布（带状网格 + 滚动噪声）
 *
 * 这里的东西都是布景：云、瀑布、树根只跟天气和风走，不表示任何数据（会亮、会转、表示"在运转"的东西都在 scene.js 和 world/ 里，
 * 一律对应真实数据，SPEC §0 第 8 条）。
 * 原创造型，程序化生成；贴图和模型见 assets/CREDITS.md（只用 CC0 / CC-BY）。
 */
import * as THREE from 'three';

const TAU = Math.PI * 2;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

export function makeRng(seed) {
  let s = (seed >>> 0) || 1;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** 平滑的二维值噪声（CPU 端造岩体用） */
function hash2(ix, iz, seed) {
  let h = (ix * 374761393 + iz * 668265263 + seed * 1442695041) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
function vnoise(x, z, seed) {
  const ix = Math.floor(x), iz = Math.floor(z), fx = x - ix, fz = z - iz;
  const ux = fx * fx * (3 - 2 * fx), uz = fz * fz * (3 - 2 * fz);
  return lerp(lerp(hash2(ix, iz, seed), hash2(ix + 1, iz, seed), ux), lerp(hash2(ix, iz + 1, seed), hash2(ix + 1, iz + 1, seed), ux), uz);
}
function fbm2(x, z, seed) { return vnoise(x, z, seed) * 0.55 + vnoise(x * 2.1 + 5.2, z * 2.1 + 1.3, seed + 7) * 0.3 + vnoise(x * 4.3 + 9.1, z * 4.3 + 3.7, seed + 13) * 0.15; }

const GLSL_NOISE = `
float skH21( vec2 p ){ p = fract( p * vec2( 123.34, 456.21 ) ); p += dot( p, p + 45.32 ); return fract( p.x * p.y ); }
float skH31( vec3 p ){ p = fract( p * vec3( 0.1031, 0.1030, 0.0973 ) ); p += dot( p, p.yzx + 33.33 ); return fract( ( p.x + p.y ) * p.z ); }
float skN2( vec2 p ){ vec2 i = floor( p ); vec2 f = fract( p ); vec2 u = f * f * ( 3.0 - 2.0 * f );
  return mix( mix( skH21( i ), skH21( i + vec2( 1.0, 0.0 ) ), u.x ), mix( skH21( i + vec2( 0.0, 1.0 ) ), skH21( i + vec2( 1.0, 1.0 ) ), u.x ), u.y ); }
float skFbm( vec2 p ){ float a = 0.5; float s = 0.0; for ( int i = 0; i < 5; i++ ) { s += a * skN2( p ); p = p * 2.03 + vec2( 17.1, 9.2 ); a *= 0.5; } return s / 0.96875; }
float skFbm3( vec2 p ){ return skN2( p ) * 0.57 + skN2( p * 2.1 + 3.0 ) * 0.29 + skN2( p * 4.3 + 7.0 ) * 0.14; }
float skBillow( vec2 p ){ float a = 0.5; float s = 0.0; for ( int i = 0; i < 4; i++ ) { s += a * ( 1.0 - abs( 2.0 * skN2( p ) - 1.0 ) ); p = p * 2.07 + vec2( 13.1, 7.7 ); a *= 0.5; } return s / 0.9375; }
`;

/* ================================================================
 * 天穹
 * ================================================================ */
export function createSky(scene, camera, track = (x) => x) {
  const uniforms = {
    uInvProj: { value: camera.projectionMatrixInverse }, uCamWorld: { value: camera.matrixWorld },
    uTop: { value: new THREE.Color(0x2f7fd8) }, uHor: { value: new THREE.Color(0xbfe2f7) }, uSea: { value: new THREE.Color(0xe9f1f8) }, uAbyss: { value: new THREE.Color(0x3b78c4) },
    uStars: { value: 0 }, uTime: { value: 0 },
    uSunDir: { value: new THREE.Vector3(0.3, 0.8, 0.3) }, uSunCol: { value: new THREE.Color(0xfff1d0) }, uSunVis: { value: 1 },
    uMoonDir: { value: new THREE.Vector3(-0.3, 0.6, -0.3) }, uMoonVis: { value: 0 }, uPhase: { value: 0.5 },
    uFlash: { value: 0 }, uCloud: { value: 0.1 }, uCloudCol: { value: new THREE.Color(0xffffff) }, uCloudShade: { value: new THREE.Color(0xa9bcd4) },
    uDrift: { value: new THREE.Vector2(0, 0) },
  };
  const m = track(new THREE.ShaderMaterial({
    uniforms,
    vertexShader: `
      uniform mat4 uInvProj; uniform mat4 uCamWorld; varying vec3 vDir;
      void main(){
        gl_Position = vec4( position.xy, 0.9999, 1.0 );
        vec4 v = uInvProj * vec4( position.xy, 1.0, 1.0 );
        vDir = mat3( uCamWorld ) * ( v.xyz / v.w );
      }`,
    fragmentShader: `
      uniform vec3 uTop; uniform vec3 uHor; uniform vec3 uSea; uniform vec3 uAbyss; uniform float uStars; uniform float uTime;
      uniform vec3 uSunDir; uniform vec3 uSunCol; uniform float uSunVis;
      uniform vec3 uMoonDir; uniform float uMoonVis; uniform float uPhase;
      uniform float uFlash; uniform float uCloud; uniform vec3 uCloudCol; uniform vec3 uCloudShade; uniform vec2 uDrift;
      varying vec3 vDir;
      ${GLSL_NOISE}
      void main(){
        vec3 d = normalize( vDir );
        float h = d.y;
        // 天顶到地平线的渐变；地平线以下是云海的远处
        vec3 col = mix( uHor, uTop, pow( clamp( h, 0.0, 1.0 ), 0.52 ) );
        col = mix( col, uSea, smoothstep( 0.02, -0.1, h ) );
        col = mix( col, uAbyss, smoothstep( -0.12, -0.62, h ) ); // 往下看：云缝里是很深的蓝
        float sd = max( dot( d, uSunDir ), 0.0 );
        float lowSun = 1.0 - smoothstep( 0.0, 0.5, uSunDir.y );
        col += uSunCol * ( pow( sd, 5.0 ) * ( 0.10 + 0.22 * lowSun ) + pow( sd, 40.0 ) * 0.28 ) * uSunVis * ( 1.0 - 0.55 * smoothstep( 0.0, 0.8, h ) );
        // 星星
        if ( uStars > 0.001 && h > -0.04 ) {
          vec3 p = d * 150.0; vec3 c = floor( p ); float hs = skH31( c );
          if ( hs > 0.955 ) {
            vec3 o = vec3( skH31( c + 1.7 ), skH31( c + 5.3 ), skH31( c + 9.1 ) );
            float dist = length( p - ( c + 0.2 + 0.6 * o ) );
            float tw = 0.6 + 0.4 * sin( uTime * ( 0.8 + hs * 3.0 ) + hs * 40.0 );
            col += vec3( 0.88, 0.93, 1.0 ) * ( 1.0 - smoothstep( 0.0, 0.2, dist ) ) * tw * uStars * smoothstep( -0.04, 0.2, h ) * ( 0.5 + ( hs - 0.955 ) / 0.045 );
          }
        }
        // 太阳
        if ( uSunVis > 0.001 ) {
          col += uSunCol * ( smoothstep( 0.99962, 0.99978, sd ) * 0.9 + pow( sd, 700.0 ) * 0.5 ) * uSunVis;
        }
        // 月亮（带月相）
        float md = dot( d, uMoonDir );
        if ( uMoonVis > 0.001 && md > 0.9 ) {
          vec3 mr = normalize( cross( vec3( 0.0, 1.0, 0.0 ), uMoonDir ) );
          vec3 mu = cross( uMoonDir, mr );
          vec2 q = vec2( dot( d, mr ), dot( d, mu ) ) / 0.034;
          float r = length( q );
          col += vec3( 0.55, 0.65, 1.0 ) * ( 1.0 - smoothstep( 0.0, 5.0, r ) ) * 0.14 * uMoonVis;
          if ( r < 1.0 ) {
            float k = cos( uPhase * 6.2831853 );
            float xt = k * sqrt( max( 0.0, 1.0 - q.y * q.y ) );
            float lit = uPhase < 0.5 ? step( xt, q.x ) : step( q.x, -xt );
            float crater = skN2( q * 3.0 + 4.0 ) * 0.12;
            vec3 mc = mix( vec3( 0.13, 0.15, 0.24 ), vec3( 0.98, 0.95, 0.85 ) - crater, lit );
            col = mix( col, mc, ( 1.0 - smoothstep( 0.9, 1.0, r ) ) * uMoonVis );
          }
        }
        // 高处的卷云和碎积云：投到头顶的一层平面上
        if ( h > 0.015 ) {
          vec2 p = d.xz / ( h + 0.16 ) * 1.25 + uDrift;
          float c = skFbm( p );
          float th = 0.74 - uCloud * 0.42;
          float m = smoothstep( th, th + 0.2, c ) * smoothstep( 0.015, 0.16, h );
          float c2 = skFbm( p + uSunDir.xz * 0.22 );
          float lit = clamp( 0.62 + ( c - c2 ) * 3.2, 0.0, 1.0 );
          col = mix( col, mix( uCloudShade, uCloudCol, lit ), m * ( 0.5 + 0.45 * uCloud ) );
        }
        // 地平线上一圈隆起的积云墙：云海的尽头
        {
          vec2 az = normalize( d.xz + vec2( 1e-5 ) );
          float bank = skFbm3( az * 2.6 + uDrift * 0.06 );
          float fine = skFbm3( az * 11.0 + vec2( h * 9.0, uDrift.x * 0.1 ) );
          float top = 0.015 + bank * 0.15 + fine * 0.035 + uCloud * 0.05;
          float m = ( 1.0 - smoothstep( top - 0.035, top, h ) ) * smoothstep( -0.2, -0.02, h );
          float lit = clamp( 0.35 + ( h + 0.03 ) / max( 0.02, top ) * 0.65 + ( fine - 0.5 ) * 0.5, 0.0, 1.0 );
          vec3 cc = mix( uCloudShade, uCloudCol, lit );
          cc = mix( uSea, cc, smoothstep( -0.03, 0.05, h ) );
          col = mix( col, cc, m * 0.92 );
        }
        col = mix( col, vec3( 0.86, 0.9, 1.0 ), uFlash );
        gl_FragColor = vec4( col, 1.0 );
        #include <colorspace_fragment>
      }`,
    depthTest: false, depthWrite: false, toneMapped: false,
  }));
  const g = track(new THREE.BufferGeometry());
  g.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
  const o = new THREE.Mesh(g, m);
  o.frustumCulled = false;
  o.renderOrder = -1000;
  scene.add(o);
  return { o, m, uniforms };
}

/* ================================================================
 * 云海
 * ================================================================ */
const SEA_LAYERS = [
  // y, 噪声尺度, 覆盖阈值（越小越满）, 不透明度, 漂移倍率, 种子偏移
  { y: -120, scale: 0.0034, cover: 0.44, alpha: 0.96, drift: 0.5, seed: 0.0, blanket: 1.0 },
  { y: -74, scale: 0.0058, cover: 0.5, alpha: 0.97, drift: 0.8, seed: 31.7, blanket: 0.8 },
  { y: -40, scale: 0.0096, cover: 0.6, alpha: 0.9, drift: 1.15, seed: 77.3, blanket: 0.25 },
];
export function createCloudSea(scene, track = (x) => x) {
  const shared = {
    uLit: { value: new THREE.Color(0xffffff) }, uShade: { value: new THREE.Color(0xa8bcd6) }, uHaze: { value: new THREE.Color(0xe9f1f8) },
    uSunDir: { value: new THREE.Vector3(0.3, 0.8, 0.3) }, uOff: { value: new THREE.Vector2(0, 0) }, uCoverAdd: { value: 0 },
    uNear: { value: 300 }, uFar: { value: 1900 }, uFlash: { value: 0 },
  };
  const geo = track(new THREE.CircleGeometry(1, 48).rotateX(-Math.PI / 2));
  const layers = SEA_LAYERS.map((L, i) => {
    const m = track(new THREE.ShaderMaterial({
      uniforms: { ...shared, uScale: { value: L.scale }, uCover: { value: L.cover }, uAlpha: { value: L.alpha }, uDrift: { value: L.drift }, uSeed: { value: L.seed }, uBlanket: { value: L.blanket } },
      vertexShader: `
        varying vec3 vW;
        void main(){ vec4 w = modelMatrix * vec4( position, 1.0 ); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`,
      fragmentShader: `
        uniform vec3 uLit; uniform vec3 uShade; uniform vec3 uHaze; uniform vec3 uSunDir; uniform vec2 uOff; uniform float uCoverAdd;
        uniform float uNear; uniform float uFar; uniform float uFlash;
        uniform float uScale; uniform float uCover; uniform float uAlpha; uniform float uDrift; uniform float uSeed; uniform float uBlanket;
        varying vec3 vW;
        ${GLSL_NOISE}
        // 大团的形状用平滑噪声，边缘叠一层"菜花"噪声：一朵朵鼓起来的积云
        float dens( vec2 p ){ return skFbm( p ) * 0.66 + skBillow( p * 2.3 + 11.0 ) * 0.34; }
        void main(){
          vec2 p = vW.xz * uScale + uOff * uDrift + uSeed;
          float dn = dens( p );
          float cv = uCover - uCoverAdd;
          float a = max( smoothstep( cv, cv + 0.06, dn ), 0.4 * smoothstep( cv - 0.1, cv + 0.02, dn ) );
          vec2 sd = normalize( uSunDir.xz + vec2( 1e-4 ) );
          float ds = dens( p + sd * 0.22 );
          // 朝太阳一侧亮、背光一侧暗；云团厚的地方更白，边上薄的地方带天色
          float thick = smoothstep( cv, cv + 0.26, dn );
          float lit = clamp( 0.5 + ( dn - ds ) * 4.2, 0.0, 1.0 ) * ( 0.5 + 0.5 * thick );
          lit = lit * ( 0.5 + 0.5 * clamp( uSunDir.y * 2.2, 0.0, 1.0 ) ) + 0.2 * thick;
          vec3 col = mix( uShade, uLit, clamp( lit, 0.0, 1.0 ) );
          float dist = length( vW - cameraPosition );
          float hz = smoothstep( uNear, uFar, dist );
          col = mix( col, uHaze, hz * 0.92 );
          a = mix( a, 1.0, hz * uBlanket );
          col = mix( col, vec3( 0.9, 0.93, 1.0 ), uFlash );
          gl_FragColor = vec4( col, a * uAlpha );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false, toneMapped: false, side: THREE.FrontSide,
    }));
    const o = new THREE.Mesh(geo, m);
    o.position.y = L.y;
    o.scale.set(3200, 1, 3200);
    o.frustumCulled = false;
    o.renderOrder = -900 + i;
    scene.add(o);
    return { o, m, L };
  });
  return {
    layers, shared,
    /** 跟着镜头目标平移（噪声按世界坐标，所以云不会跟着滑） */
    follow(x, z) { for (const l of layers) l.o.position.set(x, l.L.y, z); },
    /** 低画质：少画最上面那层薄云 */
    setQuality(q) { layers[2].o.visible = q !== 'low'; },
  };
}

/* ================================================================
 * 浮空岛的岩底
 * ================================================================ */
const ROCK_STRATA = [0x6b7d4a, 0x8a7458, 0x9b8468, 0x7d6a58, 0x8f7f72, 0x6e625a, 0x857a70, 0x5f5650, 0x4b4541];

/** 矩形（可带圆角）边界上的点：t ∈ [0,1) 顺时针绕一圈，返回 [x, z]（相对中心） */
function rectPoint(t, hw, hd, round) {
  const r = Math.min(round, hw * 0.9, hd * 0.9);
  const sx = 2 * (hw - r), sz = 2 * (hd - r), arc = (Math.PI / 2) * r;
  const per = 2 * sx + 2 * sz + 4 * arc;
  let s = ((t % 1) + 1) % 1 * per;
  const seg = [sx, arc, sz, arc, sx, arc, sz, arc];
  let k = 0;
  while (k < 7 && s > seg[k]) { s -= seg[k]; k++; }
  const u = seg[k] > 0 ? s / seg[k] : 0;
  switch (k) {
    case 0: return [-hw + r + u * sx, -hd];
    case 1: { const a = -Math.PI / 2 + u * Math.PI / 2; return [hw - r + Math.cos(a) * r, -hd + r + Math.sin(a) * r]; }
    case 2: return [hw, -hd + r + u * sz];
    case 3: { const a = u * Math.PI / 2; return [hw - r + Math.cos(a) * r, hd - r + Math.sin(a) * r]; }
    case 4: return [hw - r - u * sx, hd];
    case 5: { const a = Math.PI / 2 + u * Math.PI / 2; return [-hw + r + Math.cos(a) * r, hd - r + Math.sin(a) * r]; }
    case 6: return [-hw, hd - r - u * sz];
    default: { const a = Math.PI + u * Math.PI / 2; return [-hw + r + Math.cos(a) * r, -hd + r + Math.sin(a) * r]; }
  }
}

/**
 * 岩底：顶圈贴着地台边（y = top），往下一圈圈收拢，底下是几根参差的岩尖。
 * rect {x0,x1,z0,z1}；opts：top 顶面高度（默认 -0.5，接在草皮边下面）、depth 最深处（默认按地台大小）、seed、
 * round 顶圈圆角、tint 整体色调（0xRRGGBB，可选，和岩层色相乘混合）、lip 顶圈外扩一点（岩沿探出去）。
 * 返回不带索引的几何体（position、normal、color），可以直接交给合批。
 */
export function rockGeometry(rect, opts = {}) {
  const W = rect.x1 - rect.x0, D = rect.z1 - rect.z0, cx = (rect.x0 + rect.x1) / 2, cz = (rect.z0 + rect.z1) / 2;
  const hw = W / 2, hd = D / 2, m = Math.min(W, D);
  const top = opts.top ?? -0.5;
  const depth = opts.depth ?? clamp(m * 0.62, 6, 46);
  const seed = (opts.seed ?? Math.round(cx * 7 + cz * 13 + W * 3)) | 0;
  const rnd = makeRng(seed * 2654435761);
  const SEG = clamp(Math.round((W + D) / 2.6), 20, 72);
  const RINGS = clamp(Math.round(depth / 2.6) + 3, 6, 13);
  const round = opts.round ?? Math.min(2.5, m * 0.12);
  const lip = opts.lip ?? 0.35;
  // 岩尖：1 个主尖 + 若干副尖，位置在地台内部
  const nTips = clamp(Math.round((W * D) / 520) + 1, 1, 5);
  const tips = [];
  for (let i = 0; i < nTips; i++) {
    tips.push({ x: (rnd() - 0.5) * W * (i ? 0.56 : 0.2), z: (rnd() - 0.5) * D * (i ? 0.56 : 0.2), d: depth * (i ? 0.5 + rnd() * 0.35 : 1), r: m * (i ? 0.16 + rnd() * 0.1 : 0.3) });
  }
  const pts = []; // [ring][seg] = Vector3
  for (let k = 0; k <= RINGS; k++) {
    const t = k / RINGS; // 0 顶圈 → 1 最里圈
    const ring = [];
    // 收拢曲线：先陡（悬崖），再往里斜收
    const shrink = k === 0 ? 1 + lip / Math.max(hw, hd) : 1 - Math.pow(t, 1.35) * 0.93;
    for (let s = 0; s < SEG; s++) {
      const u = s / SEG;
      const [bx, bz] = rectPoint(u, hw, hd, round);
      const n = fbm2(bx * 0.12 + 3.1, bz * 0.12 + k * 0.37, seed) - 0.5;
      const n2 = vnoise(bx * 0.45 + k * 1.3, bz * 0.45, seed + 3) - 0.5;
      const sc = shrink * (1 + (k === 0 ? 0 : n * 0.34 * t + n2 * 0.1));
      let x = bx * sc, z = bz * sc;
      // 这一点下面最深能到多少：离哪个岩尖近就跟哪个
      let dmax = depth * 0.2;
      for (const tp of tips) {
        const dd = Math.hypot(x - tp.x, z - tp.z);
        dmax = Math.max(dmax, tp.d * (1 - smooth(0, tp.r * 3.2, dd) * 0.82));
      }
      let y = top - dmax * Math.pow(t, 0.82) * (1 + n * 0.3) - (k === 0 ? 0 : 0.5 + Math.abs(n2) * 1.4);
      if (k === 1) { y = top - 1.3 - Math.abs(n2) * 1.6; x = bx * (1 + 0.02 + n2 * 0.03); z = bz * (1 + 0.02 + n2 * 0.03); } // 第一圈几乎垂直：一圈崖壁
      ring.push(new THREE.Vector3(cx + x, y, cz + z));
    }
    pts.push(ring);
  }
  const pos = [], col = [];
  const cA = new THREE.Color(), cB = new THREE.Color(), tint = opts.tint != null ? new THREE.Color(opts.tint) : null;
  const strata = (y, jitter) => {
    const f = clamp((top - y) / Math.max(1, depth) * (ROCK_STRATA.length - 1) + jitter, 0, ROCK_STRATA.length - 1.001);
    const i = Math.floor(f);
    cA.setHex(ROCK_STRATA[i]).lerp(cB.setHex(ROCK_STRATA[i + 1]), smooth(0.35, 0.65, f - i));
    if (tint) cA.lerp(tint, 0.42);
    return cA;
  };
  const tri = (a, b, c) => {
    const yy = (a.y + b.y + c.y) / 3;
    const j = (hash2(Math.round(a.x * 3), Math.round(c.z * 3), seed) - 0.5) * 0.9;
    const cc = strata(yy, j);
    const shade = 0.9 + hash2(Math.round(b.x * 5), Math.round(a.z * 5), seed + 1) * 0.2;
    for (const p of [a, b, c]) { pos.push(p.x, p.y, p.z); col.push(cc.r * shade, cc.g * shade, cc.b * shade); }
  };
  for (let k = 0; k < RINGS; k++) {
    for (let s = 0; s < SEG; s++) {
      const s1 = (s + 1) % SEG;
      const a = pts[k][s], b = pts[k][s1], c = pts[k + 1][s1], d = pts[k + 1][s];
      // 顺时针绕（从上往下看），外法线朝外
      if ((k + s) & 1) { tri(a, b, c); tri(a, c, d); } else { tri(a, b, d); tri(b, c, d); }
    }
  }
  // 底：最里圈收到主尖
  const tip0 = tips[0];
  const apex = new THREE.Vector3(cx + tip0.x, top - depth * 1.06, cz + tip0.z);
  for (let s = 0; s < SEG; s++) tri(pts[RINGS][s], pts[RINGS][(s + 1) % SEG], apex);
  // 副岩尖：独立的小倒锥，嵌在岩底里
  for (let i = 1; i < tips.length; i++) {
    const tp = tips[i], n = 7, r = tp.r * 0.9;
    const base = top - depth * 0.3, ap = new THREE.Vector3(cx + tp.x + (rnd() - 0.5) * 2, top - tp.d * 1.15, cz + tp.z + (rnd() - 0.5) * 2);
    const ringP = [];
    for (let s = 0; s < n; s++) { const a = (s / n) * TAU + rnd() * 0.3; ringP.push(new THREE.Vector3(cx + tp.x + Math.cos(a) * r * (0.8 + rnd() * 0.4), base + rnd() * 1.5, cz + tp.z + Math.sin(a) * r * (0.8 + rnd() * 0.4))); }
    for (let s = 0; s < n; s++) tri(ringP[s], ringP[(s + 1) % n], ap);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  g.computeVertexNormals();
  return g;
}

/** 绕着岛漂的碎浮石：返回 [{x,y,z,s,ry}]，调用方用自己的单位几何体去摆 */
export function debrisAround(rect, opts = {}) {
  const W = rect.x1 - rect.x0, D = rect.z1 - rect.z0, cx = (rect.x0 + rect.x1) / 2, cz = (rect.z0 + rect.z1) / 2;
  const rnd = makeRng(((opts.seed ?? Math.round(cx * 11 + cz * 5)) | 0) * 40503 + 17);
  const n = opts.count ?? clamp(Math.round((W + D) / 14), 2, 9);
  const out = [];
  for (let i = 0; i < n; i++) {
    const a = rnd() * TAU, e = 1.08 + rnd() * 0.22;
    out.push({ x: cx + Math.cos(a) * (W / 2) * e, y: -4 - rnd() * 14, z: cz + Math.sin(a) * (D / 2) * e, s: 0.6 + rnd() * 1.9, ry: rnd() * TAU, tilt: (rnd() - 0.5) * 0.6 });
  }
  return out;
}

/**
 * 岩底垂下来的树根和藤：一组下垂的细锥管（顶点色）。返回不带索引的几何体（position、normal、color）。
 */
export function rootsGeometry(rect, opts = {}) {
  const W = rect.x1 - rect.x0, D = rect.z1 - rect.z0, cx = (rect.x0 + rect.x1) / 2, cz = (rect.z0 + rect.z1) / 2;
  const rnd = makeRng(((opts.seed ?? Math.round(cx * 3 + cz * 17)) | 0) * 9973 + 5);
  const n = opts.count ?? clamp(Math.round((W + D) / 5), 6, 30);
  const top = opts.top ?? -1.2;
  const pos = [], col = [];
  const c = new THREE.Color();
  const P = (x, y, z) => new THREE.Vector3(x, y, z);
  for (let i = 0; i < n; i++) {
    const u = rnd();
    const [bx, bz] = rectPoint(u, W / 2, D / 2, 2);
    const inset = 0.9 - rnd() * 0.25;
    let x = cx + bx * inset, z = cz + bz * inset, y = top - 1 - rnd() * 3;
    const len = 3 + rnd() * (opts.len ?? 9), segs = 5, r0 = 0.1 + rnd() * 0.16;
    const sway = [(rnd() - 0.5) * 0.9, (rnd() - 0.5) * 0.9];
    const vine = rnd() < 0.45;
    c.setHex(vine ? (rnd() < 0.5 ? 0x5f8a45 : 0x6f9a4e) : (rnd() < 0.5 ? 0x6a4e37 : 0x7b5c41));
    let prev = null;
    for (let k = 0; k <= segs; k++) {
      const t = k / segs;
      const px = x + sway[0] * t * t * len * 0.25 + Math.sin(t * 5 + i) * 0.18, pz = z + sway[1] * t * t * len * 0.25 + Math.cos(t * 4 + i * 1.7) * 0.18, py = y - len * t;
      const r = r0 * (1 - t * 0.85);
      const cur = [P(px - r, py, pz - r * 0.6), P(px + r, py, pz - r * 0.6), P(px, py, pz + r)];
      if (prev) {
        for (let e = 0; e < 3; e++) {
          const a = prev[e], b = prev[(e + 1) % 3], c2 = cur[(e + 1) % 3], d = cur[e];
          for (const p of [a, c2, b, a, d, c2]) { pos.push(p.x, p.y, p.z); col.push(c.r, c.g, c.b); }
        }
      }
      prev = cur;
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  g.computeVertexNormals();
  return g;
}

/* ================================================================
 * 瀑布
 * ================================================================ */
/**
 * falls.add({x, z, y0, y1, w, dir})：在 (x, z) 处从 y0 落到 y1 的一挂水，宽 w，dir 是水冲出去的方向（弧度，0 = +x）。
 * 水流速度跟雨量走一点（下雨水更大），别的不表示数据。
 */
export function createWaterfalls(scene, track = (x) => x) {
  const uniforms = { uTime: { value: 0 }, uCol: { value: new THREE.Color(0xbfe6f5) }, uFoam: { value: new THREE.Color(0xffffff) }, uFlow: { value: 1 }, uLight: { value: 1 } };
  const m = track(new THREE.ShaderMaterial({
    uniforms,
    vertexShader: `
      attribute float aSeed; varying vec2 vUv; varying float vSeed;
      void main(){ vUv = uv; vSeed = aSeed; gl_Position = projectionMatrix * modelViewMatrix * vec4( position, 1.0 ); }`,
    fragmentShader: `
      uniform float uTime; uniform vec3 uCol; uniform vec3 uFoam; uniform float uFlow; uniform float uLight;
      varying vec2 vUv; varying float vSeed;
      ${GLSL_NOISE}
      void main(){
        // vUv.y：0 顶 → 1 底；水越往下越散成雾
        float t = uTime * ( 0.55 + 0.25 * uFlow );
        float streak = skN2( vec2( vUv.x * 14.0 + vSeed * 7.0, vUv.y * 3.0 - t * 2.4 ) ) * 0.6 + skN2( vec2( vUv.x * 37.0 + vSeed, vUv.y * 9.0 - t * 4.1 ) ) * 0.4;
        float edge = smoothstep( 0.0, 0.16, vUv.x ) * smoothstep( 1.0, 0.84, vUv.x );
        float fade = 1.0 - smoothstep( 0.55, 1.0, vUv.y );
        float a = edge * ( 0.5 + 0.5 * streak ) * ( 0.35 + 0.65 * fade ) * smoothstep( 0.0, 0.03, vUv.y );
        a *= 1.0 - smoothstep( 0.82, 1.0, vUv.y ) * ( 0.6 + 0.4 * streak );
        vec3 col = mix( uCol, uFoam, smoothstep( 0.55, 0.9, streak ) * 0.8 + vUv.y * 0.35 ) * uLight;
        if ( a < 0.02 ) discard;
        gl_FragColor = vec4( col, a * 0.9 );
        #include <colorspace_fragment>
      }`,
    transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
  }));
  const group = new THREE.Group();
  scene.add(group);
  const list = [];
  function add(o) {
    const w = o.w ?? 2, y0 = o.y0 ?? 0, y1 = o.y1 ?? -40, dir = o.dir ?? 0, SEG = 14;
    const h = y0 - y1, out = o.out ?? 2.2;
    const pos = [], uv = [], seed = [], idx = [];
    const sd = Math.random() * 10;
    const cx = Math.cos(dir), sz = Math.sin(dir);
    for (let k = 0; k <= SEG; k++) {
      const t = k / SEG;
      // 抛物线：先平着冲出去一点，再直落；越往下越宽
      const f = out * (1 - Math.pow(1 - Math.min(1, t * 2.2), 2)) + t * 0.6;
      const y = y0 - h * t * t * 0.55 - h * t * 0.45;
      const ww = w * (1 + t * 0.9) * 0.5;
      const px = o.x + cx * f, pz = o.z + sz * f;
      pos.push(px - sz * ww, y, pz + cx * ww, px + sz * ww, y, pz - cx * ww);
      uv.push(0, t, 1, t);
      seed.push(sd, sd);
      if (k < SEG) { const a = k * 2; idx.push(a, a + 2, a + 1, a + 1, a + 2, a + 3); }
    }
    const g = track(new THREE.BufferGeometry());
    g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
    g.setAttribute('aSeed', new THREE.Float32BufferAttribute(seed, 1));
    g.setIndex(idx);
    const mesh = new THREE.Mesh(g, m);
    mesh.renderOrder = 5;
    group.add(mesh);
    list.push(mesh);
    return mesh;
  }
  return { add, group, uniforms, list, m };
}

export { TAU as SKY_TAU, smooth as skySmooth, clamp as skyClamp, lerp as skyLerp, fbm2 as skyFbm2 };

/* ================================================================
 * 主堡：天池东岸的三层环形石城，城顶一棵巨树
 * ================================================================ */
export const CITADEL = { x: 90, z: -4, r: 15, sc: 1.3 }; // r 是没放大时一层环城的半径，sc 是整体放大倍数

/**
 * buildCitadel({ Bld, batch, G, M, mat, dynMat, falls }) → { crystal, core, rings, top }
 * 全部静态零件进 batch（老城的静态合批）；只有两颗水晶是单独的网格，由调用方按"中台活着没有"点亮（真实数据）。
 * 造型原创：三层带拱廊的环形城墙、铜绿尖顶的塔、巨树、岩底下悬着的浮空石。
 */
export function buildCitadel(kit) {
  const { Bld, batch, G, M, mat, dynMat, falls } = kit;
  const { x: CX, z: CZ, r: R1, sc: SC } = CITADEL;
  const b = new Bld(batch, CX, CZ, 0, SC);
  const rnd = makeRng(8642);
  const stoneA = mat(0xcfc7b3, { det: 'wall' }), stoneB = mat(0xb9b09c, { det: 'wall' }), stoneC = mat(0xa39a87, { det: 'wall' }), moss = mat(0x7ea35a, { det: 'moss' }), mossD = mat(0x5f8a47, { det: 'moss' });
  const dark = mat(0x343a46, { r: 0.95 }), copper = M.roofTeal, copperD = mat(0x3b8577), brass = M.gold, terrace = mat(0x8fbf66, { det: 'grass' }), pave = mat(0xd9d0ba, { det: 'tile' });
  const bark = mat(0x6f5138), barkD = mat(0x5b4230), leafA = mat(0x3f8046), leafB = mat(0x4f9a4e), leafC = mat(0x69b257), leafD = mat(0x2f6a3d);

  // 岩底（近圆形，比老城的岩体更深）+ 树根
  const RW = (R1 + 2) * SC;
  const rect = { x0: CX - RW, x1: CX + RW, z0: CZ - RW, z1: CZ + RW };
  batch.addGeo(rockGeometry(rect, { top: -0.4, depth: 62, seed: 777, round: RW, lip: 0.6 }), M.rockV);
  batch.addGeo(rootsGeometry(rect, { top: -1.2, count: 30, len: 18, seed: 99 }), M.rockV);
  for (const d of debrisAround(rect, { count: 9, seed: 21 })) b.put(G.ico(0), M.rock, (d.x - CX) / SC, (d.y - 4) / SC, (d.z - CZ) / SC, d.s, d.s * 0.72, d.s * 0.9, d.tilt, d.ry, 0);
  b.put(G.cyl(28), terrace, 0, -0.5, 0, R1 + 2.2, 0.5, R1 + 2.2); // 城脚的草坡

  // 一层环城：实心多边柱 + 每面一个拱洞、壁柱、垛口
  function tier(R, y0, h, faces, opts = {}) {
    b.put(G.cyl(faces), opts.wall || stoneA, 0, y0, 0, R, h, R);
    b.put(G.cyl(faces), stoneC, 0, y0, 0, R + 0.18, 0.55, R + 0.18); // 墙脚
    b.put(G.cyl(faces), stoneB, 0, y0 + h - 0.42, 0, R + 0.26, 0.42, R + 0.26); // 压顶
    b.put(G.cyl(faces), opts.floor || terrace, 0, y0 + h, 0, R - 0.5, 0.12, R - 0.5); // 台面
    const ap = R * Math.cos(Math.PI / faces), fw = 2 * R * Math.sin(Math.PI / faces);
    for (let i = 0; i < faces; i++) {
      // G.cyl 的棱在 θ = i·2π/n（从 +z 起算），面心在两条棱中间
      const th = ((i + 0.5) / faces) * TAU, nx = Math.sin(th), nz = Math.cos(th), ry = th;
      const aw = fw * 0.5, ah = h * 0.5;
      const arch = opts.skip && opts.skip(i) ? false : true;
      if (arch) {
        b.put(G.box(), dark, nx * (ap - 0.14), y0 + 0.75, nz * (ap - 0.14), aw, ah, 0.4, 0, ry, 0);
        b.put(G.halfCyl(), dark, nx * (ap + 0.06), y0 + 0.75 + ah, nz * (ap + 0.06), aw / 2, aw / 2, 0.2, 0, ry, 0);
        b.put(G.box(), stoneC, nx * (ap + 0.1), y0 + 0.55, nz * (ap + 0.1), aw + 0.5, 0.22, 0.3, 0, ry, 0); // 窗台
      }
      // 壁柱在棱上
      const te = (i / faces) * TAU, ex = Math.sin(te), ez = Math.cos(te);
      b.put(G.box(), stoneB, ex * (R + 0.05), y0, ez * (R + 0.05), 0.62, h, 0.62, 0, te, 0);
      // 垛口
      if (opts.merlons !== false) {
        for (const o of [-0.3, 0, 0.3]) {
          const tx = -nz * fw * o, tz = nx * fw * o;
          b.put(G.box(), stoneA, nx * (ap + 0.02) + tx, y0 + h, nz * (ap + 0.02) + tz, fw * 0.17, 0.52, 0.5, 0, ry, 0);
        }
      }
      // 墙上的青苔和垂藤（随机几面）
      if (rnd() < 0.42) b.put(G.box(), rnd() < 0.5 ? moss : mossD, nx * (ap + 0.07) - nz * fw * (rnd() - 0.5) * 0.5, y0 + h - 0.4 - (1 + rnd() * 2.2), nz * (ap + 0.07) + nx * fw * (rnd() - 0.5) * 0.5, 0.5 + rnd() * 0.9, 1 + rnd() * 2.2, 0.16, 0, ry, 0);
    }
  }
  function tower(ang, R, y0, h, r) {
    const x = Math.sin(ang) * R, z = Math.cos(ang) * R;
    b.put(G.cyl(10), stoneB, x, y0, z, r, h, r);
    b.put(G.cyl(10), stoneC, x, y0, z, r + 0.14, 0.6, r + 0.14);
    b.put(G.cyl(10), stoneA, x, y0 + h - 0.5, z, r + 0.28, 0.6, r + 0.28);
    b.put(G.cone(10), copper, x, y0 + h + 0.1, z, r + 0.5, r * 2.3, r + 0.5);
    b.put(G.cyl(6), brass, x, y0 + h + 0.1 + r * 2.25, z, 0.07, 0.9, 0.07);
    b.put(G.oct(), brass, x, y0 + h + 0.1 + r * 2.25 + 1.0, z, 0.2, 0.2, 0.2);
    // 窗：朝外的一小条
    for (let k = 0; k < 2; k++) b.put(G.box(), M.win, x + Math.sin(ang) * (r - 0.03), y0 + h * (0.42 + k * 0.28), z + Math.cos(ang) * (r - 0.03), 0.34, 0.7, 0.14, 0, ang, 0);
  }
  const T1 = { R: R1, y: 0, h: 5.5, n: 28 }, T2 = { R: 10.4, y: 5.5, h: 5.3, n: 22 }, T3 = { R: 6.3, y: 10.8, h: 4.6, n: 16 };
  tier(T1.R, T1.y, T1.h, T1.n);
  tier(T2.R, T2.y, T2.h, T2.n, { wall: stoneA });
  tier(T3.R, T3.y, T3.h, T3.n, { floor: pave });
  for (let i = 0; i < 7; i++) tower((i / 7) * TAU + 0.2, T1.R - 0.2, 0, 8.6, 1.7);
  for (let i = 0; i < 5; i++) tower((i / 5) * TAU + 0.75, T2.R - 0.1, T2.y, 7.8, 1.3);
  // 台面上的小树丛和石亭
  for (let i = 0; i < 22; i++) {
    const a = rnd() * TAU, onT1 = rnd() < 0.6, rr = onT1 ? lerp(T2.R + 1.2, T1.R - 1.6, rnd()) : lerp(T3.R + 1, T2.R - 1.4, rnd());
    const y = onT1 ? T1.h : T2.y + T2.h, s = 0.5 + rnd() * 0.5;
    b.put(G.cyl(5), bark, Math.sin(a) * rr, y, Math.cos(a) * rr, 0.14 * s, 0.9 * s, 0.14 * s);
    b.put(G.ico(0), [leafB, leafC, leafA][i % 3], Math.sin(a) * rr, y + 0.9 * s + 0.5 * s, Math.cos(a) * rr, 0.95 * s, 0.85 * s, 0.95 * s, rnd(), rnd() * 3, 0);
  }
  // 朝天池（西）的大台阶和城门
  const gate = -Math.PI / 2; // 朝 -x
  for (let k = 0; k < 9; k++) b.put(G.box(), k % 2 ? stoneB : stoneA, -T1.R - 4.6 + k * 0.52, 0, 0, 0.56, 0.3 + k * 0.6, 4.4);
  b.put(G.box(), stoneB, -T1.R + 0.1, T1.h, 0, 1.6, 4.4, 5.4);
  b.put(G.box(), dark, -T1.R - 0.72, T1.h + 0.0, 0, 0.3, 2.4, 2.2);
  b.put(G.halfCyl(), dark, -T1.R - 0.62, T1.h + 2.4, 0, 1.1, 1.1, 0.2, 0, gate, 0);
  b.put(G.prism(), copperD, -T1.R + 0.1, T1.h + 4.4, 0, 2.2, 1.5, 6.2);

  // 巨树：树干、板根、大枝、树冠
  const TY = T3.y + T3.h;
  const trunk = [[3.1, 2.5, 5.2], [2.5, 2.1, 5.0], [2.1, 1.7, 4.6], [1.7, 1.25, 4.2]];
  let ty = TY, lean = 0;
  for (const [rb, rt, hh] of trunk) {
    b.put(G.fr(rt / rb, 9), bark, lean, ty, lean * 0.4, rb, hh, rb, 0, ty * 0.3, 0);
    ty += hh - 0.15;
    lean += 0.28;
  }
  const crownY = ty;
  for (let i = 0; i < 9; i++) { // 板根：从树脚斜撑到台面外
    const psi = (i / 9) * TAU + rnd() * 0.3, L = 6 + rnd() * 2.6, phi = 1.95 + rnd() * 0.15; // 从树干上斜着撑下来
    b.put(G.fr(0.25, 6), i % 2 ? bark : barkD, Math.cos(psi) * 1.7, TY + 3.4, Math.sin(psi) * 1.7, 1.05, L, 1.05, 0, -psi, -phi);
  }
  for (let i = 0; i < 6; i++) { // 沿城墙垂下去的粗根
    const a = (i / 6) * TAU + 0.5 + rnd() * 0.4, L = 9 + rnd() * 6;
    b.put(G.fr(0.3, 6), barkD, Math.sin(a) * (T3.R + 0.35), TY + 0.2, Math.cos(a) * (T3.R + 0.35), 0.55, -L, 0.55, 0, a, 0);
  }
  const limbs = [];
  for (let i = 0; i < 8; i++) { // 大枝
    const psi = (i / 8) * TAU + rnd() * 0.5, phi = 0.75 + rnd() * 0.45, L = 8 + rnd() * 5, y0 = crownY - 6.5 + rnd() * 4.5;
    b.put(G.fr(0.5, 7), i % 2 ? bark : barkD, lean, y0, lean * 0.4, 0.95, L, 0.95, 0, -psi, -phi);
    limbs.push([lean + Math.sin(phi) * Math.cos(psi) * L, y0 + Math.cos(phi) * L, lean * 0.4 + Math.sin(phi) * Math.sin(psi) * L]);
  }
  const leaves = [leafA, leafB, leafC, leafD, leafB, leafA];
  const blob = (x, y, z, r, k) => b.put(G.ico(1), leaves[k % leaves.length], x, y, z, r, r * (0.66 + rnd() * 0.14), r, rnd() * 0.5, rnd() * 3, 0);
  limbs.forEach(([x, y, z], i) => { blob(x, y + 1.5, z, 5.2 + rnd() * 2.2, i); blob(x * 0.62 + (rnd() - 0.5) * 3, y + 3.5 + rnd() * 2, z * 0.62 + (rnd() - 0.5) * 3, 4.8 + rnd() * 2, i + 2); });
  for (let i = 0; i < 12; i++) { const a = rnd() * TAU, rr = rnd() * 8; blob(lean + Math.cos(a) * rr, crownY + 3.5 + rnd() * 6, lean * 0.4 + Math.sin(a) * rr, 5 + rnd() * 2.8, i + 1); }
  for (let i = 0; i < 7; i++) { const a = (i / 7) * TAU + rnd(), rr = 11 + rnd() * 4; blob(lean + Math.cos(a) * rr, crownY - 0.5 + rnd() * 3, lean * 0.4 + Math.sin(a) * rr, 3.6 + rnd() * 1.6, i); }
  blob(lean, crownY + 10.5, lean * 0.4, 6.2, 2);
  for (let i = 0; i < 12; i++) { // 垂下来的气根和藤
    const a = rnd() * TAU, rr = 6 + rnd() * 8, L = 4 + rnd() * 7;
    b.put(G.cyl(4), i % 3 ? mossD : barkD, lean + Math.cos(a) * rr, crownY - 1 - L + rnd() * 2, lean * 0.4 + Math.sin(a) * rr, 0.07, L, 0.07);
  }
  const top = crownY + 15;

  // 从二层台落进天池的水
  b.put(G.box(), stoneC, -T1.R - 0.5, T1.h - 1.5, 6, 1.3, 0.5, 1.8); // 出水口
  if (falls) falls.add({ x: CX - (T1.R + 0.9) * SC, z: CZ + 6 * SC, y0: (T1.h - 1.05) * SC, y1: -0.3, w: 1.8, dir: Math.PI, out: 1.8 });

  // 两颗水晶（单独的网格）：二层台朝老城一侧的"城心水晶"，和岩底下悬着的"浮空石"
  const crystalM = dynMat(0x8feaf5, { e: 0x59e6ff, ei: 0.2, r: 0.18 });
  const crystal = new THREE.Mesh(G.oct(), crystalM);
  crystal.scale.set(0.9 * SC, 1.9 * SC, 0.9 * SC);
  crystal.position.set(CX - 8.3 * SC, (T2.y + T2.h + 3.4) * SC, CZ - 4.6 * SC);
  crystal.castShadow = true;
  b.put(G.cyl(8), stoneB, -8.3, T2.y + T2.h, -4.6, 1.0, 0.7, 1.0);
  b.put(G.cyl(8), brass, -8.3, T2.y + T2.h + 0.7, -4.6, 0.72, 0.22, 0.72);
  const core = new THREE.Mesh(G.oct(), crystalM);
  core.scale.set(2.6, 4.4, 2.6);
  core.position.set(CX, -76, CZ);
  const rings = [];
  for (let i = 0; i < 3; i++) {
    const ring = new THREE.Mesh(G.torus(4.6 + i * 1.5, 0.16, 5, 28), M.gold);
    ring.position.copy(core.position);
    ring.rotation.set(Math.PI / 2 + (i - 1) * 0.5, i * 1.1, 0);
    rings.push(ring);
  }
  return { crystal, core, rings, crystalM, top: top * SC, x: CX, z: CZ };
}

/* ================================================================
 * 飞艇：有任务在跑才离港巡航，没有就系在主堡的塔边（真实数据，由调用方给"几艘在飞"）
 * ================================================================ */
/**
 * createAirships({ Bld, Batch, G, M, mat, scene }) → { setFlying(n), update(dt, time, wind), list }
 * 一共 3 艘。setFlying(n)：n 艘巡航，其余回港系泊；螺旋桨只在巡航时转。
 */
export function createAirships(kit) {
  const { Bld, Batch, G, M, mat, scene } = kit;
  const hull = mat(0xf1e7cf, { r: 0.7 }), hull2 = mat(0xd9c9a3, { r: 0.7 }), band = mat(0xb5793f, { r: 0.45, m: 0.5 }), fin = M.roofTeal, wood = M.wood, woodD = M.woodDark, rope = mat(0x4b4338);
  const batch = new Batch();
  const b = new Bld(batch, 0, 0);
  // 气囊：拉长的多面体，三道铜箍；吊舱、尾翼、缆绳
  b.put(G.ico(2), hull, 0, 0, 0, 5.6, 1.9, 1.9);
  b.put(G.ico(1), hull2, 0.2, -0.35, 0, 5.2, 1.6, 1.75);
  for (const [x, r] of [[-2.6, 1.62], [0, 1.94], [2.6, 1.62]]) b.put(G.torus(1, 0.045, 5, 18), band, x, 0, 0, r, r, r, 0, Math.PI / 2, 0);
  b.put(G.cone(8), band, 5.45, 0, 0, 0.5, 0.9, 0.5, 0, 0, -Math.PI / 2);
  b.put(G.box(), wood, 0.3, -3.05, 0, 3.0, 0.72, 1.0);
  b.put(G.box(), woodD, 0.3, -3.15, 0, 3.3, 0.14, 1.16);
  b.put(G.prism(), woodD, 1.95, -3.05, 0, 0.5, 0.72, 1.0, 0, 0, -Math.PI / 2);
  for (const x of [-0.7, 0.2, 1.1]) for (const z of [-0.51, 0.51]) b.put(G.box(), M.win, x, -2.82, z, 0.42, 0.3, 0.05);
  for (const [x, z] of [[-0.9, -0.4], [-0.9, 0.4], [1.5, -0.4], [1.5, 0.4]]) b.put(G.cyl(4), rope, x, -2.36, z, 0.03, 0.9, 0.03);
  b.put(G.box(), fin, -4.7, 0.2, 0, 1.9, 1.9, 0.08);
  b.put(G.box(), fin, -4.7, -2.0, 0, 1.6, 1.5, 0.08);
  b.put(G.box(), fin, -4.7, -0.05, 0, 1.9, 0.08, 3.6);
  b.put(G.box(), band, -1.2, -2.6, 0, 0.5, 0.3, 0.5); // 发动机
  const proto = new THREE.Group();
  batch.build(proto, { cast: false, receive: false });
  const propGeo = new THREE.BoxGeometry(0.08, 1.7, 0.22);
  const DOCKS = [
    { x: CITADEL.x + 24, y: 19, z: CITADEL.z - 16, ry: 0.5 },
    { x: CITADEL.x + 27, y: 13.5, z: CITADEL.z + 6, ry: -0.3 },
    { x: CITADEL.x + 12, y: 25, z: CITADEL.z + 27, ry: 2.6 },
  ];
  const ROUTES = [
    { cx: 8, cz: -2, rx: 118, rz: 92, y: 30, sp: 0.022, ph: 0.4 },
    { cx: 20, cz: 6, rx: 78, rz: 58, y: 23, sp: -0.03, ph: 2.6 },
    { cx: -6, cz: 0, rx: 150, rz: 118, y: 38, sp: 0.017, ph: 4.4 },
  ];
  const list = DOCKS.map((dock, i) => {
    const g = new THREE.Group();
    for (const ch of proto.children) g.add(new THREE.Mesh(ch.geometry, ch.material)); // 飞在半空，影子落不到谁身上：不投影，省一遍绘制
    const prop = new THREE.Group();
    prop.add(new THREE.Mesh(propGeo, woodD), new THREE.Mesh(propGeo, woodD));
    prop.children[1].rotation.x = Math.PI / 2;
    prop.position.set(-1.55, -2.45, 0);
    g.add(prop);
    // 系泊缆：只在回港时显示
    const tether = new THREE.Mesh(G.cyl(4), rope);
    tether.scale.set(0.035, 9, 0.035);
    tether.position.set(0.3, -12.1, 0);
    g.add(tether);
    g.position.set(dock.x, dock.y, dock.z);
    g.rotation.y = dock.ry;
    const s = 1 + i * 0.12;
    g.scale.setScalar(s);
    scene.add(g);
    return { g, prop, tether, dock, route: ROUTES[i], fly: 0, want: 0, a: ROUTES[i].ph, pos: new THREE.Vector3(dock.x, dock.y, dock.z), heading: dock.ry };
  });
  const _p = new THREE.Vector3();
  return {
    list,
    setFlying(n) { list.forEach((s, i) => { s.want = i < n ? 1 : 0; }); },
    update(dt, time) {
      for (const s of list) {
        s.fly += (s.want - s.fly) * (1 - Math.exp(-dt / 2.5));
        const R = s.route;
        if (s.want || s.fly > 0.02) s.a += dt * R.sp * (0.25 + 0.75 * s.fly);
        _p.set(R.cx + Math.cos(s.a) * R.rx, R.y + Math.sin(time * 0.3 + R.ph) * 1.2, R.cz + Math.sin(s.a) * R.rz);
        const k = s.fly * s.fly * (3 - 2 * s.fly);
        const px = lerp(s.dock.x, _p.x, k), py = lerp(s.dock.y, _p.y, k) + Math.sin(time * 0.5 + R.ph) * 0.25 * (1 - k), pz = lerp(s.dock.z, _p.z, k);
        // 航向：巡航时沿航线的切线，回港时慢慢转回泊位的朝向
        const tx = -Math.sin(s.a) * R.rx * Math.sign(R.sp), tz = Math.cos(s.a) * R.rz * Math.sign(R.sp);
        const hFly = Math.atan2(-tz, tx);
        let dh = (k > 0.5 ? hFly : s.dock.ry) - s.heading;
        dh = ((dh + Math.PI) % TAU + TAU) % TAU - Math.PI;
        s.heading += dh * (1 - Math.exp(-dt / 1.6));
        s.g.position.set(px, py, pz);
        s.g.rotation.y = s.heading;
        s.g.rotation.z = Math.sin(time * 0.4 + R.ph) * 0.02;
        s.prop.rotation.x += dt * 14 * s.fly;
        s.tether.visible = s.fly < 0.06;
      }
    },
  };
}

/* ================================================================
 * 飞鸟：白天绕着主堡和巨树盘旋的一小群（布景，跟昼夜走，不表示数据）
 * ================================================================ */
export function createBirds(scene, track = (x) => x, count = 14) {
  const g = track(new THREE.BufferGeometry());
  // 一只鸟 = 两片三角形翅膀；aWing：-1 左翼尖 / +1 右翼尖 / 0 身体
  g.setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0.35, 0, 0, -0.35, -1.1, 0, -0.1, 0, 0, 0.35, 1.1, 0, -0.1, 0, 0, -0.35], 3));
  g.setAttribute('aWing', new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 0], 1));
  const m = track(new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uCol: { value: new THREE.Color(0xf4f1ea) }, uVis: { value: 1 } },
    vertexShader: `
      attribute float aWing; uniform float uTime; varying float vS;
      void main(){
        vec3 p = position;
        float ph = instanceMatrix[3].x * 0.7 + instanceMatrix[3].z * 0.3;
        p.y += aWing * sin( uTime * 7.0 + ph ) * 0.55;
        vS = 0.75 + 0.25 * aWing;
        gl_Position = projectionMatrix * modelViewMatrix * instanceMatrix * vec4( p, 1.0 );
      }`,
    fragmentShader: `
      uniform vec3 uCol; uniform float uVis; varying float vS;
      void main(){
        if ( uVis < 0.02 ) discard;
        gl_FragColor = vec4( uCol * vS, uVis );
        #include <colorspace_fragment>
      }`,
    side: THREE.DoubleSide, transparent: true, depthWrite: false,
  }));
  const im = new THREE.InstancedMesh(g, m, count);
  im.frustumCulled = false;
  scene.add(im);
  const rnd = makeRng(4711);
  const birds = [];
  for (let i = 0; i < count; i++) birds.push({ a: rnd() * TAU, r: 18 + rnd() * 26, y: 38 + rnd() * 26, sp: (0.1 + rnd() * 0.08) * (i % 5 === 0 ? -1 : 1), ph: rnd() * 6, s: 0.55 + rnd() * 0.35 });
  const _m4 = new THREE.Matrix4(), _q = new THREE.Quaternion(), _e = new THREE.Euler(), _v = new THREE.Vector3(), _s = new THREE.Vector3();
  return {
    im, m,
    update(dt, time, daylight) {
      m.uniforms.uTime.value = time;
      m.uniforms.uVis.value = clamp(daylight * 1.4 - 0.2, 0, 1);
      im.visible = m.uniforms.uVis.value > 0.02;
      if (!im.visible) return;
      birds.forEach((bd, i) => {
        bd.a += dt * bd.sp;
        const x = CITADEL.x + Math.cos(bd.a) * bd.r, z = CITADEL.z + Math.sin(bd.a) * bd.r * 0.8, y = bd.y + Math.sin(time * 0.35 + bd.ph) * 3;
        _e.set(0, -bd.a + (bd.sp > 0 ? 0 : Math.PI), Math.sign(bd.sp) * -0.25);
        _m4.compose(_v.set(x, y, z), _q.setFromEuler(_e), _s.setScalar(bd.s));
        im.setMatrixAt(i, _m4);
      });
      im.instanceMatrix.needsUpdate = true;
    },
  };
}
