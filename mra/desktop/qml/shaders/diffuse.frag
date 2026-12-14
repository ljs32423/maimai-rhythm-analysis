#version 440
// Filter the low-resolution dialog backdrop once. The background fills gaps between cards.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 pixel;
};
layout(binding = 1) uniform sampler2D field;
layout(binding = 2) uniform sampler2D skyTexture;

void main() {
    vec2 p = qt_TexCoord0;
    vec4 blur = vec4(0.0);
    // The four bilinear weights per axis approximate an eight-sample Gaussian kernel.
    for (int i = 0; i < 4; ++i) {
        float x = float(i) - 1.5;
        for (int j = 0; j < 4; ++j) {
            float y = float(j) - 1.5;
            float weight = (abs(x) < 1.0 ? 0.36 : 0.14) * (abs(y) < 1.0 ? 0.36 : 0.14);
            blur += texture(field, p + vec2(x, y) * pixel * 1.8) * weight;
        }
    }
    vec3 color = blur.rgb + texture(skyTexture, p).rgb * (1.0 - blur.a);
    fragColor = vec4(color, 1.0) * qt_Opacity;
}
