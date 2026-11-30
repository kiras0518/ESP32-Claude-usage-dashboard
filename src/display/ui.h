#pragma once

#include <TFT_eSPI.h>
#include <stdint.h>
#include "../config/config.h"

// Minimal drawing contract used by mascot.h. The original ui.h came from the
// Claude Buddy firmware and pulled in that app's entire state model; this
// project only needs the sprite, poses, and mascot palette.
extern TFT_eSprite g_spr;
extern TFT_eSprite& spr;

enum Arm : uint8_t { A_SIDE, A_DOWN, A_MID, A_UP };
enum Legs : uint8_t { L_STAND, L_W1, L_W2, L_TUCK };
enum Eyes : uint8_t { E_OPEN, E_BLINK, E_CLOSED, E_WIDE, E_HAPPY, E_X };

struct Pose {
    uint8_t aL = A_SIDE;
    uint8_t aR = A_SIDE;
    uint8_t legs = L_STAND;
    uint8_t eyes = E_OPEN;
    int8_t dy = 0;
    int8_t by = 0;
    int8_t ex = 0;
    int8_t ey = 0;
    uint16_t col = COL_ORANGE;
    bool blush = false;
};

struct GuyFrame {
    int ox;
    int oy;
    int s;
    int dy;
};

static constexpr uint16_t C_BODY  = COL_ORANGE;
static constexpr uint16_t C_EYE   = COL_BG;
static constexpr uint16_t C_BLUSH = 0xFD11;
static constexpr uint16_t C_BUB   = COL_TEXT;
static constexpr uint16_t C_MID   = COL_MUTED;
static constexpr uint16_t C_FAINT = COL_TRACK;
static constexpr uint16_t C_WARN  = COL_AMBER;
static constexpr uint16_t C_DROP  = COL_BLUE;
