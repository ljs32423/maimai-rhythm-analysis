#version 440

// All distances are logical pixels. The same lens works at different screen scales.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 extent;
    vec2 origin;
    vec2 viewport;
    vec2 pointer;
    vec4 material; // radius, blur radius, tint amount, inner edge width
    vec4 tint;
    float hover;
};
layout(binding = 1) uniform sampler2D field;

vec3 frost(vec2 uv, vec2 d) {
    vec2 diag = d * 0.72;
    return (texture(field, uv).rgb * 0.20
          + (texture(field, uv + vec2(d.x, 0.0)).rgb + texture(field, uv - vec2(d.x, 0.0)).rgb
          +  texture(field, uv + vec2(0.0, d.y)).rgb + texture(field, uv - vec2(0.0, d.y)).rgb) * 0.12
          + (texture(field, uv + diag).rgb + texture(field, uv - diag).rgb
          +  texture(field, uv + vec2(-diag.x, diag.y)).rgb
          +  texture(field, uv + vec2(diag.x, -diag.y)).rgb) * 0.08);
}

void main() {
    vec2 p = qt_TexCoord0 * extent;
    vec2 h = extent * 0.5;
    float r = min(material.x, min(h.x, h.y));
    vec2 q = abs(p - h) - h + vec2(r);
    vec2 rounded = max(q, vec2(0.0));
    float dist = r - length(rounded) - min(max(q.x, q.y), 0.0);
    float aa = max(fwidth(dist), 0.44);
    float mask = smoothstep(-aa * 0.45, aa * 0.55, dist);
    vec2 n = rounded / max(length(rounded), 0.001);
    if (dot(n, n) < 0.01) n = q.x > q.y ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
    n *= sign(p - h);

    // A rounded lens turns incoming rays towards its center, most strongly at the rim.
    float bevel = 1.0 - smoothstep(0.0, min(r, material.w), dist);
    float lens = bevel * bevel;
    vec3 color = tint.rgb * material.z;
    // The window behind normal panes is solid black. Only dialogs need texture reads.
    if (material.y > 0.0) {
        vec2 shift = n * lens * min(24.0, r * 0.93);
        vec2 uv = (origin + p - shift) / viewport;
        vec2 delta = material.y * (1.0 - 0.58 * lens) / viewport;
        color = mix(frost(uv, delta), tint.rgb, material.z - lens * 0.12);
    }
    float sheen = pow(1.0 - qt_TexCoord0.y, 2.0);
    float hotspot = clamp(1.0 - length((pointer - p) / max(78.0, h.x)), 0.0, 1.0);
    vec2 light = normalize(vec2(-0.58, -0.82));
    float facing = dot(n, light);
    float rim = 1.0 - smoothstep(0.8 - aa * 0.5, 0.8 + aa * 0.75, dist);
    float glint = pow(abs(facing), 5.0);
    float rimLight = 0.11 + 0.27 * glint + 0.10 * max(0.0, facing) + 0.38 * hover * hotspot;
    vec3 spec = mix(vec3(0.82, 0.91, 1.0), vec3(1.0), glint);
    color += vec3(0.036, 0.037, 0.040) + vec3(0.069, 0.070, 0.073) * sheen;
    color += spec * (0.038 * bevel + 0.084 * lens * glint);
    color += vec3(0.078, 0.119, 0.145) * hover * hotspot * hotspot;
    color += spec * rim * rimLight;
    color += vec3(0.035, 0.050, 0.057) * hover;
    fragColor = vec4(color, 1.0) * mask * qt_Opacity;
}
