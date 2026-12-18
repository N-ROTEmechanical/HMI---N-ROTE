/*
 * N-ROTE CAN moduly – přiřazení pinů STM32G0B1CBT6 (LQFP48).
 *
 * JEDINÉ místo, kde jsou piny. Zdroj: netlist DPS
 *   - revize-bourns/hardware/CAN-light.kicad_pcb, CAN-button.kicad_pcb
 *   - CAN-TOUCH/v55/release/CAN-TOUCH-V55.kicad_pcb
 * vytaženo 2026-12-17 z podkladů na Macu (čísla padů U2/U102 -> síť).
 * Shoduje se i s původním FW revize-prumysl/firmware (PB8/PB9, PA0, PA1-4,
 * PA6/PA7/PB0/PB1, PC6).
 *
 * Společné všem deskám:
 *   pad 47 PB8  CAN_RX  FDCAN1_RX AF3  -> TCAN1042 RXD
 *   pad 48 PB9  CAN_TX  FDCAN1_TX AF3  -> TCAN1042 TXD (STB transceiveru je natvrdo v GND)
 *   pad 33 PA11 USB_DM, pad 34 PA12 USB_DP (USB-C, servis – zatím nepoužito)
 *   pad 35 PA13 SWDIO, pad 36 PA14 SWCLK/BOOT0, pad 10 PF2 NRST
 *
 * CAN-light:
 *   pad 11 PA0  LED_DATA_MCU  TIM2_CH1 AF2 -> SN74LVC1T45 (3,3 V -> 5 V) -> svorka DATA
 *
 * CAN-button:
 *   pad 12-15 PA1..PA4  BTN_IN1..4  optočlen, aktivní v 0 (stisk = log. 0)
 *   pad 17 PA6  LAMP_PWM1 TIM3_CH1 AF1
 *   pad 18 PA7  LAMP_PWM2 TIM3_CH2 AF1
 *   pad 19 PB0  LAMP_PWM3 TIM3_CH3 AF1
 *   pad 20 PB1  LAMP_PWM4 TIM3_CH4 AF1
 *   pad 30 PC6  OUTPUT_ARM, aktivní v 1, HW pull-down; AND (74LVC08) s každým PWM
 *               -> TPS4H160 IN1..4. Diagnostické ST výstupy TPS4H160 NEJSOU zapojené.
 *
 * CAN-TOUCH V5.5:
 *   pad 11 PA0  LED_DATA_MCU  TIM2_CH1 AF2 -> SN74LVC1T45 -> D1..D20 WS2812B-2020
 *   pad 45 PB6  SCL  I2C1_SCL AF6 (pull-up 4k7 R111)
 *   pad 46 PB7  SDA  I2C1_SDA AF6 (pull-up 4k7 R112)
 *   CY8CMBR3116 XRES má jen RC (R11/C26), HI (pin 23) nezapojen -> polling.
 *   Elektrody (pohled od LED, zámeček dole), CSx = vstup CY8CMBR3116:
 *     E1 CS8, E2 CS6, E3 CS0, E4 CS10, E5 CS4 (střed), E6 CS1, E7 CS12,
 *     E8 CS14, E9 CS3, E10 CS2 (GUARD prstenec), SHIELD = CS15/SH (pin 9).
 *   Pořadí po směru hodin od 12 h: E2, E3, E6, E9, E8, E7, E4, E1 (krok 45°).
 */
#ifndef NR_PINOUT_H
#define NR_PINOUT_H

#define PIN_CAN_RX_PORT     GPIOB
#define PIN_CAN_RX          8u
#define PIN_CAN_TX_PORT     GPIOB
#define PIN_CAN_TX          9u
#define AF_FDCAN1           3u

#define PIN_LED_DATA_PORT   GPIOA
#define PIN_LED_DATA        0u
#define AF_TIM2_CH1         2u

#define PIN_BTN_PORT        GPIOA
#define PIN_BTN_FIRST       1u      /* PA1..PA4 */

#define AF_TIM3             1u
#define PIN_LAMP1_PORT      GPIOA
#define PIN_LAMP1           6u
#define PIN_LAMP2_PORT      GPIOA
#define PIN_LAMP2           7u
#define PIN_LAMP3_PORT      GPIOB
#define PIN_LAMP3           0u
#define PIN_LAMP4_PORT      GPIOB
#define PIN_LAMP4           1u
#define PIN_ARM_PORT        GPIOC
#define PIN_ARM             6u

#define PIN_I2C_SCL_PORT    GPIOB
#define PIN_I2C_SCL         6u
#define PIN_I2C_SDA_PORT    GPIOB
#define PIN_I2C_SDA         7u
#define AF_I2C1             6u

/* CY8CMBR3116: CS index pro 8 segmentů po směru hodin od 12 h. */
#define TOUCH_RING_CS       { 6u, 0u, 1u, 3u, 14u, 12u, 10u, 8u }
#define TOUCH_CENTER_CS     4u
#define TOUCH_GUARD_CS      2u

#endif
