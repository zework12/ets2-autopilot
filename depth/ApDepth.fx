// ETS2 Autopilot: уменьшенная копия буфера глубины для программы автопилота.
// Ничего не рисует на экране — пишет только в свою текстуру ApDepthOut,
// дополнение ap_depth.addon64 забирает её в общую память.

texture ApDepthIn : DEPTH;
sampler ApDepthSampler { Texture = ApDepthIn; MinFilter = POINT; MagFilter = POINT; MipFilter = POINT; };

texture ApDepthOut { Width = 480; Height = 270; Format = R32F; };

void VS(in uint id : SV_VertexID, out float4 pos : SV_Position, out float2 uv : TEXCOORD)
{
    uv.x = (id == 2) ? 2.0 : 0.0;
    uv.y = (id == 1) ? 2.0 : 0.0;
    pos = float4(uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
}

float PS(float4 pos : SV_Position, float2 uv : TEXCOORD) : SV_Target
{
    return tex2Dlod(ApDepthSampler, float4(uv, 0, 0)).x;   // сырая глубина, без пересчёта
}

technique ApDepth < ui_tooltip = "ETS2 Autopilot: depth for the autopilot program (draws nothing)"; >
{
    pass { VertexShader = VS; PixelShader = PS; RenderTarget = ApDepthOut; }
}
