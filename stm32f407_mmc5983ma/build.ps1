param([string]$CubeRoot = "$env:USERPROFILE/STM32Cube/Repository/STM32Cube_FW_F4_V1.28.3")
$ErrorActionPreference = 'Stop'
$CubeRoot = (Resolve-Path -LiteralPath $CubeRoot).Path
$hal = "$CubeRoot/Drivers/STM32F4xx_HAL_Driver"
$cmsis = "$CubeRoot/Drivers/CMSIS"
$device = "$cmsis/Device/ST/STM32F4xx"
# The VG and ZG packages have identical flash and SRAM sizes.
$linker = "$CubeRoot/Projects/STM32F4-Discovery/Templates/STM32CubeIDE/STM32F407VGTX_FLASH.ld"
$outDir = "$PSScriptRoot/build"
New-Item -ItemType Directory -Path $outDir -Force | Out-Null
Copy-Item "$hal/Inc/stm32f4xx_hal_conf_template.h" "$outDir/stm32f4xx_hal_conf.h"
$sources = @("$PSScriptRoot/main.c", "$device/Source/Templates/system_stm32f4xx.c",
             "$device/Source/Templates/gcc/startup_stm32f407xx.s")
foreach ($module in 'hal','hal_cortex','hal_gpio','hal_i2c','hal_uart','hal_rcc') {
    $sources += "$hal/Src/stm32f4xx_$module.c"
}
$flags = @('-mcpu=cortex-m4', '-mthumb', '-Os', '-ffunction-sections', '-fdata-sections',
           '-DSTM32F407xx', '-DUSE_HAL_DRIVER', "-I$outDir", "-I$hal/Inc",
           "-I$device/Include", "-I$cmsis/Include", '--specs=nano.specs', '--specs=nosys.specs')
& arm-none-eabi-gcc @flags @sources "-T$linker" '-Wl,--gc-sections' -o "$outDir/compass.elf"
if ($LASTEXITCODE) { throw 'ARM compilation or link failed' }
& arm-none-eabi-objcopy -O ihex "$outDir/compass.elf" "$outDir/compass.hex"
if ($LASTEXITCODE) { throw 'HEX generation failed' }
Write-Output "$outDir/compass.hex"
