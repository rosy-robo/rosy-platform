package io.github.livsbittt.rosy.pilot

// Role facade over generated RosyTokenColors (single shared/web/native-tokens.gradle exporter).
object PilotColors {
    val background: Int get() = RosyTokenColors.Ground
    val foreground: Int get() = RosyTokenColors.Ink
    val muted: Int get() = RosyTokenColors.InkQuiet
    val rose: Int get() = RosyTokenColors.BrandRose
    val card: Int get() = RosyTokenColors.GroundCard
    val pressed: Int get() = RosyTokenColors.GroundCard2
    val disabled: Int get() = RosyTokenColors.GroundSoft
}
