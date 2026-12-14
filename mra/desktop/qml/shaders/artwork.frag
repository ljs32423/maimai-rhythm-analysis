#version 440
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 dimensions;
    vec2 crop;
    float radius;
};
layout(binding = 1) uniform sampler2D image;

void main() {
    vec2 q = abs((qt_TexCoord0 - 0.5) * dimensions) - dimensions * 0.5 + radius;
    float d = length(max(q, vec2(0.0))) + min(max(q.x, q.y), 0.0) - radius;
    float a = max(fwidth(d), 0.5);
    float mask = 1.0 - smoothstep(-a, 0.0, d);
    vec4 pix = texture(image, (qt_TexCoord0 - 0.5) * crop + 0.5);
    float edge = smoothstep(-1.1, -0.2, d);
    vec3 highlight = vec3(0.85, 0.94, 1.0) * (0.15 + 0.4 * (1.0 - qt_TexCoord0.y));
    fragColor = vec4(mix(pix.rgb, highlight * pix.a, edge * 0.58), pix.a) * qt_Opacity * mask;
}
