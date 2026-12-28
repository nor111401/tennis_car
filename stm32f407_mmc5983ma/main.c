#include "stm32f4xx_hal.h"
#include <stdio.h>
#include <string.h>

#define MMC_ADDRESS (0x30u << 1) /* STM32 HAL takes the shifted address. */
#define REG_XOUT 0x00u
#define REG_STATUS 0x08u
#define REG_CTRL0 0x09u
#define REG_CTRL1 0x0au
#define REG_PRODUCT_ID 0x2fu
#define AUTO_SR_AND_MEASURE 0x21u

static I2C_HandleTypeDef bus = { .Instance = I2C1 };
static UART_HandleTypeDef serial = { .Instance = USART1 };

void SysTick_Handler(void)
{
    HAL_IncTick();
}

static void print_line(const char *text)
{
    HAL_UART_Transmit(&serial, (uint8_t *)text, strlen(text), 100);
}

static void init_pins(void)
{
    __HAL_RCC_GPIOA_CLK_ENABLE();
    __HAL_RCC_GPIOB_CLK_ENABLE();
    __HAL_RCC_USART1_CLK_ENABLE();
    __HAL_RCC_I2C1_CLK_ENABLE();
    GPIO_InitTypeDef pins = {
        .Pin = GPIO_PIN_9, .Mode = GPIO_MODE_AF_PP,
        .Speed = GPIO_SPEED_FREQ_HIGH, .Alternate = GPIO_AF7_USART1
    };
    HAL_GPIO_Init(GPIOA, &pins);
    pins.Pin = GPIO_PIN_6 | GPIO_PIN_7;
    pins.Mode = GPIO_MODE_AF_OD;
    pins.Alternate = GPIO_AF4_I2C1;
    HAL_GPIO_Init(GPIOB, &pins);
}

static HAL_StatusTypeDef read_regs(uint8_t reg, uint8_t *data, uint16_t length)
{
    return HAL_I2C_Mem_Read(&bus, MMC_ADDRESS, reg, I2C_MEMADD_SIZE_8BIT,
                            data, length, 50);
}

static HAL_StatusTypeDef write_reg(uint8_t reg, uint8_t value)
{
    return HAL_I2C_Mem_Write(&bus, MMC_ADDRESS, reg, I2C_MEMADD_SIZE_8BIT,
                             &value, 1, 50);
}

static const char *identify_and_reset(void)
{
    uint8_t id;
    if (read_regs(REG_PRODUCT_ID, &id, 1) != HAL_OK)
        return "ERROR: no I2C response at 0x30\r\n";
    if (id != 0x30)
        return "ERROR: unexpected product ID\r\n";
    if (write_reg(REG_CTRL1, 0x80) != HAL_OK)
        return "ERROR: sensor reset failed\r\n";
    HAL_Delay(20);
    return NULL;
}

/* Bits 7:6, 5:4, 3:2 of byte 6 complete X, Y and Z respectively. */
static uint32_t raw_axis(const uint8_t data[7], unsigned axis)
{
    return ((uint32_t)data[2 * axis] << 10)
         | ((uint32_t)data[2 * axis + 1] << 2)
         | ((data[6] >> (6 - 2 * axis)) & 3u);
}

static const char *sample_and_print(void)
{
    uint8_t status, data[7];
    if (write_reg(REG_CTRL0, AUTO_SR_AND_MEASURE) != HAL_OK)
        return "ERROR: trigger failed\r\n";
    uint32_t start = HAL_GetTick();
    do {
        if (read_regs(REG_STATUS, &status, 1) != HAL_OK)
            return "ERROR: status read failed\r\n";
        if (status & 1u)
            break;
        if (HAL_GetTick() - start >= 50)
            return "ERROR: measurement timeout\r\n";
        HAL_Delay(1);
    } while (1);
    if (read_regs(REG_XOUT, data, sizeof(data)) != HAL_OK)
        return "ERROR: data read failed\r\n";
    char line[80];
    snprintf(line, sizeof(line), "raw X=%lu Y=%lu Z=%lu\r\n",
             (unsigned long)raw_axis(data, 0), (unsigned long)raw_axis(data, 1),
             (unsigned long)raw_axis(data, 2));
    print_line(line);
    return NULL;
}

int main(void)
{
    HAL_Init(); /* Power-on HSI at 16 MHz, APB prescalers at reset values. */
    init_pins();
    serial.Init.BaudRate = 115200;
    serial.Init.WordLength = UART_WORDLENGTH_8B;
    serial.Init.Mode = UART_MODE_TX;
    serial.Init.StopBits = UART_STOPBITS_1;
    serial.Init.Parity = UART_PARITY_NONE;
    if (HAL_UART_Init(&serial) != HAL_OK)
        for (;;) {}
    print_line("\r\nSTM32F407 MMC5983MA\r\n");
    bus.Init.ClockSpeed = 100000;
    bus.Init.DutyCycle = I2C_DUTYCYCLE_2;
    bus.Init.AddressingMode = I2C_ADDRESSINGMODE_7BIT;
    for (;;) {
        const char *error = "ERROR: I2C init failed\r\n";
        if (HAL_I2C_Init(&bus) == HAL_OK)
            error = identify_and_reset();
        if (!error)
            print_line("MMC5983MA ID=0x30 OK\r\n");
        while (!error) {
            error = sample_and_print();
            HAL_Delay(200);
        }
        print_line(error);
        HAL_I2C_DeInit(&bus);
        HAL_Delay(1000);
    }
}
