// Настройки TFT_eSPI для этого проекта.
// Библиотека сама подключает этот файл из папки скетча вместо своего User_Setup.h,
// поэтому менять её файлы не нужно и обновление библиотеки ничего не сбросит.
// Файл должен лежать в одной папке с esp32.ino.
#pragma once

#define USER_SETUP_LOADED

// --- Дисплей ---
#define ST7789_DRIVER
#define TFT_WIDTH 240
#define TFT_HEIGHT 320
#define TFT_RGB_ORDER 0 // 0 = BGR; если красный и синий перепутаны, поставьте 1

// --- Пины (ESP32-C3) ---
#define TFT_MOSI 6
#define TFT_SCLK 4
#define TFT_CS   7
#define TFT_DC   8
#define TFT_RST  10
#define TFT_MISO 5
#define TFT_BL   3
#define TFT_BACKLIGHT_ON HIGH
#define TOUCH_CS 2

// --- Шрифты ---
#define LOAD_GLCD
#define LOAD_FONT2
#define LOAD_FONT4

// --- Частоты SPI ---
#define SPI_FREQUENCY       80000000
#define SPI_READ_FREQUENCY  6000000
#define SPI_TOUCH_FREQUENCY 2500000

// TFT_eSPI 2.5.43 на ESP32-C3 передаёт в REG_SPI_BASE номер 1, а новые версии ядра ESP32
// знают только номер 2 и возвращают нулевой адрес: плата падает в tft.init().
// У C3 один пользовательский SPI, поэтому адрес всегда один и тот же.
#if defined(CONFIG_IDF_TARGET_ESP32C3)
  #include "soc/soc.h"
  #undef REG_SPI_BASE
  #define REG_SPI_BASE(i) DR_REG_SPI2_BASE
#endif
