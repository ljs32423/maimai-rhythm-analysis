#version 440
// Adapted from shayann07/liquidglass, ports/qt/LiquidGlass/shaders/liquidglass.frag.
// Copyright 2026 Shayan. Apache-2.0 (see liquidglass/LICENSE and liquidglass/NOTICE).
// MRA: specialize the lens and dual-lobe lighting for circular corners, use mipmapped
// album art / a frozen dialog backdrop, and steer the light with the pointer.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 extent;
    vec2 origin;
    vec2 viewport;
    vec2 pointer;
    vec4 material; // radius in logical px, source (none / cover / dialog / tabs), density, cover width or tab travel
    vec4 tint;
    float hover;
};
layout(binding = 1) uniform sampler2D field;

// On a circular bevel, the sine of the incidence angle falls linearly with depth.
// Snell's law with n = 1.5. Return tan(incident - transmitted) without atan/asin.
float snellShift(float incident) {
    float transmitted = incident / 1.5;
    float ci = sqrt(max(0.0, 1.0 - incident * incident));
    float ct = sqrt(1.0 - transmitted * transmitted);
    return (incident * ct - ci * transmitted) / (ci * ct + incident * transmitted);
}

vec3 refractField(vec2 uv, vec2 split, float level, float edge) {
    vec3 c = textureLod(field, uv, level).rgb;
    if (edge > 0.0) {
        c.r = textureLod(field, uv + split, level).r;
        c.b = textureLod(field, uv - split, level).b;
    }
    return c;
}

void main() {
    vec2 p = qt_TexCoord0 * extent;
    vec2 h = extent * 0.5;
    float r = min(material.x, min(h.x, h.y));
    vec2 q = abs(p - h) - h + r;
    vec2 corner = max(q, vec2(0.0));
    float arc = length(corner);
    float depth = r - arc - min(max(q.x, q.y), 0.0);
    float aa = max(fwidth(depth), 0.4);
    float mask = smoothstep(-0.5 * aa, 0.5 * aa, depth);
    vec2 n = arc > 0.001 ? corner / arc : (q.x > q.y ? vec2(1.0, 0.0) : vec2(0.0, 1.0));
    n *= sign(p - h);

    vec2 hand = (pointer - p) / clamp(h.y * 1.5, 85.0, 165.0);
    float touch = hover * exp2(-2.0 * dot(hand, hand));
    vec2 tilt = (clamp(pointer / extent, 0.0, 1.0) - 0.5) * hover;
    float band = max(1.0, r * 0.88);
    float slope = clamp(1.0 - depth / band, 0.0, 1.0);
    float lens = snellShift(slope);
    float edge = 1.0 - smoothstep(1.0, max(1.1, band * 0.77), depth);
    vec2 shift = n * lens * r * (1.4 + 0.6 * touch) * smoothstep(0.0, 1.8, depth);
    vec2 ray = p - shift + (pointer - p) * (touch * 0.18);

    vec3 color = tint.rgb;
    if (material.y > 2.5) {
        if (material.w > 0.0) {
            vec2 lookup = p + material.w * ((h - p) * 0.12 + n * lens * 4.0);
            vec4 ink = texture(field, (origin + lookup) / viewport);
            color = ink.rgb + color * (1.0 - ink.a);
        }
    } else if (material.y > 1.5) {
        // Snapshot at half logical resolution. Only the bevel resolves small details.
        vec2 uv = (origin + ray) / viewport;
        float level = mix(3.68, 0.35, edge);
        vec3 bg = refractField(uv, shift * 0.062 / viewport, level, edge);
        // Roll off light from white jackets under captions, leaving the rim clear.
        float y = dot(bg, vec3(0.213, 0.715, 0.072));
        float transmission = (1.0 - material.z) / (1.0 + 1.2 * y * (1.0 - edge));
        color += (bg + (bg - y) * 0.72) * (transmission + 0.29 * edge);
        touch *= 0.38;
    } else if (material.y > 0.5) {
        // One softly focused enlargement of the jacket. Keep the centre dark for type.
        vec2 uv = (ray - h) / extent.x + 0.5 - tilt * 0.075;
        float level = max(0.0, log2(max(1.0, material.w / 12.0)) - 2.0 * edge - 0.85 * touch);
        vec3 bg = refractField(uv, shift * 0.08 / extent.x, level, edge);
        float y = dot(bg, vec3(0.213, 0.715, 0.072));
        float focus = 1.0 - smoothstep(0.0, 0.62, qt_TexCoord0.x);
        float amount = (0.17 + 0.40 * focus + 0.13 * touch) * (1.0 - material.z);
#ifndef CLASSIC_GLASS
        // The coarsest mip is the jacket average. Keep a subdued pool of colour
        // behind the jacket and let the pointer reveal more local detail.
        vec3 album = textureLod(field, vec2(0.5), 10.0).rgb;
        vec3 wash = mix(album, bg, 0.52 + 0.28 * touch);
        float lum = dot(wash, vec3(0.213, 0.715, 0.072));
        vec3 chroma = max(vec3(-0.07), (wash - lum) * 1.48 + 0.33 * lum);
        float fade = (1.0 - qt_TexCoord0.y) * 0.18 + 0.44 * focus;
        color += chroma * (0.12 + fade + hover * 0.11 + touch * 0.28) * (1.0 - material.z);
        color += bg * edge * (0.025 + touch * 0.09);
#else
        color += (0.63 * y + (bg - y) * 1.55) * amount;
        color += bg * edge * (0.07 + 0.06 * focus + touch * 0.14);
#endif
    } else {
        // On pure black, a cool reflection still travels along the curved glass.
        vec2 reflection = (ray - h) / h - tilt;
        vec3 cool = mix(vec3(0.13, 0.11, 0.21), vec3(0.06, 0.19, 0.27), qt_TexCoord0.x);
        color += (vec3(0.036) + cool * (0.32 + 0.36 * reflection.y * reflection.y)) * (1.0 - material.z);
    }

    // A sharp reflected light and a dimmer light on the opposite side.
    vec2 light = normalize(vec2(-0.58, -0.82) + tilt * 0.94);
    float facing = dot(n, light);
    float f = min(abs(facing), 1.0);
    float lobe = 0.47 * pow(f, 41.0) + 0.53 * pow(f, 1.8);
    float pole = lobe * (facing > 0.0 ? 1.0 : 0.79);
    float u = qt_TexCoord0.x;
    float v = qt_TexCoord0.y;
    float sweep = abs(u + v - 1.0);
    pole *= 0.46 + 0.65 * sweep;
    float hairline = 1.0 - smoothstep(0.82 - 0.5 * aa, 0.82 + 0.5 * aa, depth);
    float bead = smoothstep(0.0, 0.6, depth) * (1.0 - smoothstep(0.6, 2.35, depth));
    vec3 white = vec3(0.93, 0.97, 1.0);
    color += vec3(0.061, 0.068, 0.081) * (1.0 - v) * (1.0 - v);
    color *= 1.0 - 0.24 * slope;
#ifndef CLASSIC_GLASS
    white *= 0.34 + 0.24 * touch;
#endif
    color += white * (0.036 + 0.21 * pole) * slope * slope;
    color += white * (0.022 + pole * 0.35 + 0.16 * touch) * bead;
    color += white * (0.09 + 0.22 * sweep * sweep + 0.52 * pole + 0.50 * touch) * hairline;
    color += vec3(0.075, 0.108, 0.135) * touch;
    fragColor = vec4(clamp(color, 0.0, 1.0), 1.0) * mask * qt_Opacity;
}
