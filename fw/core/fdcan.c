/*
 * FDCAN1 v režimu klasického CANu. Message RAM STM32G0 má pevné rozložení
 * (212 slov): 28 std filtrů, 8 ext filtrů, RX FIFO0 3x18 slov (offset 44),
 * RX FIFO1 (98), TX event (152), TX buffery 3x18 slov (158).
 * Příjem: všechny standardní datové rámce do FIFO0, přerušení je přesune
 * do SW fronty (32 rámců), aby blokující I2C ani zápis flash nezpůsobil ztrátu.
 */
#include "fdcan.h"
#include "config.h"
#include "hw.h"
#include "pinout.h"
#include "rate_scan.h"

#define RX_FIFO0_WORD  44u
#define TX_BUF_WORD    158u
#define ELEMENT_WORDS  18u
#define RXQ_SIZE       32u
#define TXQ_SIZE       16u
#define BUS_OFF_RESTART_MS 100u

static volatile uint32_t *const ram = (volatile uint32_t *)SRAMCAN_BASE;

static can_frame_t rxq[RXQ_SIZE];
static volatile uint8_t rx_head, rx_tail;
static volatile uint32_t rx_overruns;
static can_frame_t txq[TXQ_SIZE];
static uint8_t tx_head, tx_tail;
static uint32_t bus_off_since, bus_off_count;
static bool in_bus_off;
static volatile bool got_frame;
static rate_scan_t scan;

static bool wait_init(bool set)
{
    for (unsigned i = 0; i < 100000u; ++i) {
        if (((FDCAN1->CCCR & FDCAN_CCCR_INIT) != 0) == set) {
            return true;
        }
    }
    return false;
}

static bool configure(uint8_t bitrate, bool listen_only)
{
    /* 64 MHz PCLK, 16 tq na bit (1 + 13 + 2), vzorkování 87,5 % */
    uint32_t brp;
    switch (bitrate) {
    case BITRATE_1000K: brp = 4; break;
    case BITRATE_250K:  brp = 16; break;
    case BITRATE_125K:  brp = 32; break;
    default:            brp = 8; break;   /* 500 kbit/s */
    }

    NVIC_DisableIRQ(TIM16_FDCAN_IT0_IRQn);
    RCC->CCIPR2 &= ~RCC_CCIPR2_FDCANSEL;   /* jádro FDCAN = PCLK */
    RCC->APBENR1 |= RCC_APBENR1_FDCANEN;
    (void)RCC->APBENR1;
    RCC->APBRSTR1 |= RCC_APBRSTR1_FDCANRST;
    RCC->APBRSTR1 &= ~RCC_APBRSTR1_FDCANRST;

    gpio_alt(PIN_CAN_RX_PORT, PIN_CAN_RX, AF_FDCAN1, false);
    gpio_alt(PIN_CAN_TX_PORT, PIN_CAN_TX, AF_FDCAN1, false);

    FDCAN1->CCCR = FDCAN_CCCR_INIT;
    if (!wait_init(true)) {
        return false;
    }
    FDCAN1->CCCR = FDCAN_CCCR_INIT | FDCAN_CCCR_CCE;    /* klasický CAN, autom. opakování */
    if (listen_only) {
        FDCAN1->CCCR |= FDCAN_CCCR_MON;
    }
    FDCAN1->NBTP = ((brp - 1u) << FDCAN_NBTP_NBRP_Pos)
                 | (12u << FDCAN_NBTP_NTSEG1_Pos)
                 | (1u << FDCAN_NBTP_NTSEG2_Pos)
                 | (1u << FDCAN_NBTP_NSJW_Pos);
    for (unsigned i = 0; i < 212u; ++i) {
        ram[i] = 0;
    }
    /* žádné filtry; nefiltrované std -> FIFO0, ext odmítnout, remote odmítnout */
    FDCAN1->RXGFC = (0u << FDCAN_RXGFC_ANFS_Pos) | (2u << FDCAN_RXGFC_ANFE_Pos)
                  | FDCAN_RXGFC_RRFS | FDCAN_RXGFC_RRFE;
    FDCAN1->TXBC = 0;                       /* TX FIFO */
    FDCAN1->IR = 0xFFFFFFFFu;
    FDCAN1->IE = FDCAN_IE_RF0NE;
    FDCAN1->ILS = 0;
    FDCAN1->ILE = FDCAN_ILE_EINT0;
    rx_head = rx_tail = 0;
    tx_head = tx_tail = 0;
    in_bus_off = false;
    NVIC_SetPriority(TIM16_FDCAN_IT0_IRQn, 1);
    NVIC_EnableIRQ(TIM16_FDCAN_IT0_IRQn);
    FDCAN1->CCCR &= ~FDCAN_CCCR_INIT;       /* CCE se vynuluje samo */
    return wait_init(false);
}

bool fdcan_init(uint8_t bitrate)
{
    got_frame = false;
    rate_scan_init(&scan, bitrate, hw_now());
    return configure(bitrate, false);
}

uint8_t fdcan_found_bitrate(void)
{
    return scan.locked ? scan.bitrate : 0xFFu;
}

void fdcan_isr(void)
{
    FDCAN1->IR = FDCAN_IR_RF0N;
    while (FDCAN1->RXF0S & FDCAN_RXF0S_F0FL) {
        uint32_t idx = (FDCAN1->RXF0S & FDCAN_RXF0S_F0GI) >> FDCAN_RXF0S_F0GI_Pos;
        volatile const uint32_t *e = ram + RX_FIFO0_WORD + idx * ELEMENT_WORDS;
        uint32_t r0 = e[0], r1 = e[1];
        uint8_t next = (uint8_t)((rx_head + 1u) % RXQ_SIZE);
        if (!(r0 & (1u << 30)) && next != rx_tail) {        /* XTD=0 */
            can_frame_t *f = &rxq[rx_head];
            f->id = (uint16_t)((r0 >> 18) & 0x7FFu);
            uint8_t dlc = (uint8_t)((r1 >> 16) & 0x0Fu);
            f->len = dlc > 8 ? 8 : dlc;
            uint32_t w0 = e[2], w1 = e[3];
            for (unsigned i = 0; i < 4; ++i) {
                f->data[i] = (uint8_t)(w0 >> (8u * i));
                f->data[4 + i] = (uint8_t)(w1 >> (8u * i));
            }
            rx_head = next;
        } else if (next == rx_tail) {
            ++rx_overruns;
        }
        FDCAN1->RXF0A = idx;
        got_frame = true;
    }
}

bool fdcan_receive(can_frame_t *f)
{
    if (rx_tail == rx_head) {
        return false;
    }
    *f = rxq[rx_tail];
    rx_tail = (uint8_t)((rx_tail + 1u) % RXQ_SIZE);
    return true;
}

static bool hw_tx(const can_frame_t *f)
{
    uint32_t st = FDCAN1->TXFQS;
    if (st & FDCAN_TXFQS_TFQF) {
        return false;
    }
    uint32_t idx = (st & FDCAN_TXFQS_TFQPI) >> FDCAN_TXFQS_TFQPI_Pos;
    volatile uint32_t *e = ram + TX_BUF_WORD + idx * ELEMENT_WORDS;
    uint32_t w0 = 0, w1 = 0;
    for (unsigned i = 0; i < 4; ++i) {
        w0 |= (uint32_t)f->data[i] << (8u * i);
        w1 |= (uint32_t)f->data[4 + i] << (8u * i);
    }
    e[0] = (uint32_t)f->id << 18;
    e[1] = (uint32_t)f->len << 16;
    e[2] = w0;
    e[3] = w1;
    __DMB();
    FDCAN1->TXBAR = 1u << idx;
    return true;
}

bool fdcan_send(uint16_t id, const uint8_t *data, uint8_t len)
{
    if (in_bus_off || scan.scanning || len > 8) {     /* při hledání rychlosti nevysílat */
        return false;
    }
    can_frame_t f = { id, len, { 0 } };
    for (uint8_t i = 0; i < len; ++i) {
        f.data[i] = data[i];
    }
    if (tx_head == tx_tail && hw_tx(&f)) {
        return true;
    }
    uint8_t next = (uint8_t)((tx_head + 1u) % TXQ_SIZE);
    if (next == tx_tail) {
        return false;
    }
    txq[tx_head] = f;
    tx_head = next;
    return true;
}

void fdcan_poll(uint32_t now)
{
    if (rate_scan_poll(&scan, got_frame, (FDCAN1->ECR & (FDCAN_ECR_REC | FDCAN_ECR_RP)) != 0u, now)) {
        got_frame = false;
        (void)configure(scan.bitrate, scan.listen_only);
    }
    bool bo = (FDCAN1->PSR & FDCAN_PSR_BO) != 0;
    if (bo && !in_bus_off) {
        in_bus_off = true;
        bus_off_since = now;
        ++bus_off_count;
        tx_head = tx_tail = 0;
    }
    if (in_bus_off) {
        /* Po bus-off je INIT=1. Po prodlevě INIT shodit -> řadič odvysílá
         * 128x11 recesivních bitů a vrátí se na sběrnici. */
        if ((FDCAN1->CCCR & FDCAN_CCCR_INIT) && now - bus_off_since >= BUS_OFF_RESTART_MS) {
            FDCAN1->CCCR &= ~FDCAN_CCCR_INIT;
        }
        if (!bo && !(FDCAN1->CCCR & FDCAN_CCCR_INIT)) {
            in_bus_off = false;
        }
        return;
    }
    while (tx_tail != tx_head && hw_tx(&txq[tx_tail])) {
        tx_tail = (uint8_t)((tx_tail + 1u) % TXQ_SIZE);
    }
}

bool fdcan_bus_off(void) { return in_bus_off; }
bool fdcan_error_passive(void) { return (FDCAN1->PSR & FDCAN_PSR_EP) != 0; }
uint8_t fdcan_tec(void) { return (uint8_t)(FDCAN1->ECR & FDCAN_ECR_TEC); }
uint8_t fdcan_rec(void) { return (uint8_t)((FDCAN1->ECR & FDCAN_ECR_REC) >> FDCAN_ECR_REC_Pos); }
uint32_t fdcan_rx_overruns(void) { return rx_overruns; }
uint32_t fdcan_bus_off_count(void) { return bus_off_count; }
