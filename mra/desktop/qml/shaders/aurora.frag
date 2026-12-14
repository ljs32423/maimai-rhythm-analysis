#version 440

// A single, cached window-sized backdrop. The folds are sampled again by glass.frag.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float aspect;
    float stage;
};

float glow(vec2 delta) {
    return exp(-dot(delta, delta));
}

vec3 fold(vec3 col, float d, vec3 light, float strength) {
    float edge = exp(-abs(d) * 36.0);
    float soft = exp(-abs(d) * 6.5);
    float core = exp(-abs(d) * 245.0);
    float under = smoothstep(-0.002, 0.006, d);
    col *= 1.0 - under * soft * 0.65 * strength;
    return col + light * strength * (core * 0.45 + edge * 0.25 + soft * (0.22 - under * 0.14));
}

void main() {
    vec2 p = qt_TexCoord0;
    float x = (p.x - 0.5) * clamp(aspect * 0.65, 0.8, 1.34) + 0.5;
    float y = p.y;
    vec3 ice = vec3(0.20, 0.88, 1.0);
    vec3 blue = vec3(0.21, 0.42, 1.0);
    vec3 violet = vec3(0.60, 0.42, 1.0);
    vec3 pink = vec3(1.0, 0.44, 0.70);
    vec3 col = vec3(0.025, 0.045, 0.105);
    col += vec3(0.03, 0.12, 0.26) * glow((p - vec2(0.16, 0.09)) * vec2(2.6, 3.1));
    col += blue * 0.38 * glow((p - vec2(0.54, 0.07)) * vec2(3.1, 4.4));
    col += pink * 0.24 * glow((p - vec2(1.04, 0.4)) * vec2(4.2, 3.1));
    col += ice * 0.28 * glow((p - vec2(0.0, 0.73)) * vec2(4.3, 2.4));

    // Upper ribbon, a narrow bright meniscus and a wider second reflection.
    float bend = 0.057 + 0.19 * cos(x * 5.6 - 1.60) + 0.31 * sin(x * 3.9 - 2.30);
    float d = y - bend;
    float crest = 0.18 + 0.82 * glow(vec2((x - 0.62) * 3.9, 0.0));
    vec3 tint = mix(ice, violet, smoothstep(0.29, 0.76, x));
    tint = mix(tint, pink, smoothstep(0.7, 0.99, x));
    col += tint * 0.28 * crest * exp(-abs(d + 0.055) * 10.0);
    col = fold(col, d, tint, crest);
    col = fold(col, d + 0.028 + 0.08 * (1.0 - sin(x * 5.8 - 1.8)), tint, crest * 0.49);

    float sweep = y - (0.48 + 0.26 * sin(4.9 * x + 0.12) - 0.43 * (x - 0.5));
    col = fold(col, sweep, mix(blue, ice, 1.0 - p.x), 0.28 + 0.33 * p.x);
    col += violet * 0.28 * glow((p - vec2(0.67, 0.89)) * vec2(3.5, 3.3));
    col = fold(col, y - 0.93 - 0.22 * cos(4.0 * x + 0.12), mix(ice, violet, p.x), 0.54);
    col *= 1.0 - 0.19 * smoothstep(0.45, 1.0, y);
    col *= mix(1.0, 0.30 + 0.5 * smoothstep(0.49, 0.92, p.x), stage);
    // Subtle ordered noise prevents visible banding in the dark areas.
    float grain = fract(52.982 * fract(dot(gl_FragCoord.xy, vec2(0.06711, 0.00584))));
    fragColor = vec4(col + (grain - 0.5) * 0.008, 1.0) * qt_Opacity;
}
