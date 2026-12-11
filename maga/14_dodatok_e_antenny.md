# ДОДАТОК Е. МОДЕЛЮВАННЯ АНТЕННИХ СИСТЕМ ТА ОБРОБКИ СИГНАЛУ

## Е.1. Python-модель FIR-фільтрації

**Лістинг Е.1 — Python-модель впливу смугової фільтрації**

```python
import numpy as np
import matplotlib.pyplot as plt

sample_rate = 10e6
sample_count = 2**15
time = np.arange(sample_count) / sample_rate

signal_frequency = 1.0e6
interference_frequency = -3.0e6
signal = 0.15 * np.exp(2j * np.pi * signal_frequency * time)
interference = 0.80 * np.exp(
    2j * np.pi * interference_frequency * time
)
rng = np.random.default_rng(0x5EED)
noise = 0.08 * (
    rng.standard_normal(sample_count)
    + 1j * rng.standard_normal(sample_count)
)
received = signal + interference + noise

filter_order = 120
tap_index = np.arange(filter_order + 1) - filter_order / 2
low_cutoff = 0.6e6
high_cutoff = 1.4e6
fir = (
    2 * high_cutoff / sample_rate
    * np.sinc(2 * high_cutoff / sample_rate * tap_index)
    - 2 * low_cutoff / sample_rate
    * np.sinc(2 * low_cutoff / sample_rate * tap_index)
)
fir *= np.hamming(filter_order + 1)

signal_response = np.sum(
    fir * np.exp(-2j * np.pi * signal_frequency / sample_rate * tap_index)
)
fir /= abs(signal_response)
filtered = np.convolve(received, fir, mode="same")

window = np.hanning(sample_count)
frequency = np.fft.fftshift(
    np.fft.fftfreq(sample_count, d=1 / sample_rate)
)
spectrum_before = np.fft.fftshift(
    np.fft.fft(received * window)
)
spectrum_after = np.fft.fftshift(
    np.fft.fft(filtered * window)
)
reference_level = np.max(np.abs(spectrum_before))
spectrum_before_db = 20 * np.log10(
    np.abs(spectrum_before) / reference_level + 1e-12
)
spectrum_after_db = 20 * np.log10(
    np.abs(spectrum_after) / reference_level + 1e-12
)

signal_index = np.argmin(
    np.abs(frequency - signal_frequency)
)
interference_index = np.argmin(
    np.abs(frequency - interference_frequency)
)
passband_noise = (
    (frequency >= low_cutoff)
    & (frequency <= high_cutoff)
    & (np.abs(frequency - signal_frequency)
       > 5 * sample_rate / sample_count)
)
noise_before_db = np.median(spectrum_before_db[passband_noise])
noise_after_db = np.median(spectrum_after_db[passband_noise])
snr_before_db = (
    spectrum_before_db[signal_index] - noise_before_db
)
snr_after_db = (
    spectrum_after_db[signal_index] - noise_after_db
)
interference_suppression_db = (
    spectrum_before_db[interference_index]
    - spectrum_after_db[interference_index]
)

print(f"In-band SNR before filtering: {snr_before_db:.2f} dB")
print(f"In-band SNR after filtering:  {snr_after_db:.2f} dB")
print(
    "Out-of-band interference suppression: "
    f"{interference_suppression_db:.2f} dB"
)

figure, axes = plt.subplots(2, 1, figsize=(10, 7), sharex=True)
axes[0].plot(
    frequency / 1e6,
    spectrum_before_db,
    linewidth=0.8,
)
axes[0].set_ylabel("Relative level, dB")
axes[0].set_xlim(-5, 5)
axes[0].set_ylim(-110, 5)
axes[0].grid(True)

axes[1].plot(
    frequency / 1e6,
    spectrum_after_db,
    linewidth=0.8,
)
axes[1].set_xlabel("Frequency, MHz")
axes[1].set_ylabel("Relative level, dB")
axes[1].set_xlim(-5, 5)
axes[1].set_ylim(-110, 5)
axes[1].grid(True)

figure.tight_layout()
figure.savefig("signal_filtering.png", dpi=160)
```


<!-- md-listing-results:start -->

![Рис. Е.1 — АЧХ моделі смугової фільтрації лістингу Е.1](./images/listings/14_dodatok_e_antenny_listing_01_signal_filtering.png)

![Рис. Е.2 — Вихідні дані моделі FIR-фільтра лістингу Е.1](./images/listings/14_dodatok_e_antenny_listing_01_output.svg)

<!-- md-listing-results:end -->

## Е.2. MomWire-моделювання дротових антен

Моделювання виконується методом моментів у пакеті MomWire [@ref:momwire]. Для порівняння використовується вільний простір без ідеальної землі. На частоті 433 МГц перебирається довжина напівхвильового диполя від 0.300 до 0.380 м. Результат моделі порівнюється з контрольними вимірюваннями геометрії макета та доступного каліброваного вимірювального обладнання.

**Лістинг Е.2 — MomWire-перебір резонансної довжини диполя**

```python
import numpy as np
import matplotlib.pyplot as plt
from momwire.deck import parse, build_solver

frequency_mhz = 433
lengths_m = np.linspace(0.300, 0.380, 17)
real_impedance = []
imag_impedance = []

for length_m in lengths_m:
    half_length = length_m / 2
    deck = f"""
CM 433 MHz dipole
CE
GW 1 21 {-half_length} 0 0 {half_length} 0 0 0.001
GE 0
EX 0 1 11 0 1.0 0.0
FR 0 1 0 0 {frequency_mhz}
XQ
EN
"""
    model = parse(deck)
    built = build_solver(
        model,
        basis="bs2",
        frequency_mhz=frequency_mhz,
    )
    admittance = built.solver.compute_port_solution().y[0, 0]
    impedance = 1 / admittance
    real_impedance.append(impedance.real)
    imag_impedance.append(impedance.imag)

figure, axes = plt.subplots(2, 1, figsize=(9, 7), sharex=True)
axes[0].plot(lengths_m * 100, real_impedance, marker="o")
axes[0].set_ylabel("Re(Z), Ohm")
axes[0].grid(True)
axes[1].plot(lengths_m * 100, imag_impedance, marker="o")
axes[1].axhline(0, color="black", linewidth=0.8)
axes[1].set_xlabel("Full dipole length, cm")
axes[1].set_ylabel("Im(Z), Ohm")
axes[1].grid(True)
figure.tight_layout()
figure.savefig("antenna_impedance_sweep.png", dpi=180)

print("Length, cm; Re(Z), Ohm; Im(Z), Ohm")
for length_m, resistance, reactance in zip(
    lengths_m,
    real_impedance,
    imag_impedance,
):
    print(
        f"{length_m * 100:.1f}; "
        f"{resistance:.2f}; "
        f"{reactance:.2f}"
    )
```


<!-- md-listing-results:start -->

![Рис. Е.3 — Діаграма вхідного опору моделі диполя лістингу Е.2](./images/listings/14_dodatok_e_antenny_listing_02_antenna_impedance_sweep.png)

![Рис. Е.4 — Вихідні дані перебору резонансної довжини лістингу Е.2](./images/listings/14_dodatok_e_antenny_listing_02_output.svg)

<!-- md-listing-results:end -->

Для початкової оцінки чвертьхвильового штиря довжину хвилі та довжину вертикального випромінювача визначають за формулами:

```math
\lambda=\frac{c}{f},
```

```math
l_{\text{штир}}\approx\frac{\lambda}{4}=\frac{c}{4f}.
```

За `f = 433 МГц` і `c ≈ 3·10^8 м/с` початкова довжина штиря становить приблизно `0,173 м`. Це геометричне наближення для тонкого провідника; кінцеву довжину уточнюють за резонансом моделі та вимірюванням `S11`, оскільки на неї впливають діаметр провідника, спосіб живлення, корпус і близькі предмети. Ідеальна земля замінюється реальною противагою — наприклад, радіальними провідниками, довжина яких також початково береться близькою до `λ/4`. Для ідеального штиря над нескінченною провідною площиною вхідний опір поблизу резонансу становить близько `36 Ом`; для підключення до 50-омного тракту потрібне узгодження або виміряна оцінка допустимого КСХ.

Колінеарна конструкція моделюється як послідовність сегментів уздовж вертикальної осі. Нижній і верхній випромінювальні сегменти мають однаковий напрямок струмового елемента. Фазозсувну котушку моделюють як індуктивне навантаження або розрив із серійним реактивним елементом.

## Е.3. Аналітичне моделювання прямокутного PCB-патчу

Для прямокутного патчу діелектрична підкладка змінює ефективну довжину хвилі. Початкове наближення ефективної діелектричної проникності:

```math
\varepsilon_{\text{eff}}=
\frac{\varepsilon_r+1}{2}
+
\frac{\varepsilon_r-1}{2}
\frac{1}{\sqrt{1+12h/w}}.
```

Початковий розмір ширини патчу:

```math
w=\frac{c}{2f_r}\sqrt{\frac{2}{\varepsilon_r+1}}.
```

Ефективна довжина резонатора:

```math
L_{\text{eff}}=\frac{c}{2f_r\sqrt{\varepsilon_{\text{eff}}}},
```

а довжина зі зчепленням країв:

```math
\Delta L=0.412h
\frac{(\varepsilon_{\text{eff}}+0.3)(w/h+0.264)}
{(\varepsilon_{\text{eff}}-0.258)(w/h+0.8)}.
```

Фізична довжина патчу наближено дорівнює `L = L_eff - 2ΔL`. Під час моделювання використовується тонка підкладка FR-4 із `ε_r≈4.4`, товщиною `h≈1.6 мм`, резонансною частотою 2.4 ГГц і живленням від мікрополосної лінії. Параметри є початковими і не замінюють повної EM-симуляції з профілем корпусу та ground plane.

**Лістинг Е.3 — порівняння антенних типів**

```python
import numpy as np
import matplotlib.pyplot as plt

c = 299792458
frequency = 2.4e9
epsilon_r = 4.4
height = 1.6e-3

antenna_width = c / (2 * frequency) * np.sqrt(
    2 / (epsilon_r + 1)
)
epsilon_eff = (
    (epsilon_r + 1) / 2
    + (epsilon_r - 1) / 2
    / np.sqrt(1 + 12 * height / antenna_width)
)
effective_length = c / (
    2 * frequency * np.sqrt(epsilon_eff)
)
edge_extension = (
    0.412 * height
    * (epsilon_eff + 0.3)
    * (antenna_width / height + 0.264)
    / (
        (epsilon_eff - 0.258)
        * (antenna_width / height + 0.8)
    )
)
patch_length = effective_length - 2 * edge_extension

print(f"epsilon_eff={epsilon_eff:.3f}")
print(f"patch_width={antenna_width * 1000:.2f} mm")
print(f"patch_length={patch_length * 1000:.2f} mm")

figure, axis = plt.subplots(figsize=(8, 5))
axis.add_patch(
    plt.Rectangle(
        (0, 0),
        patch_length * 1000,
        antenna_width * 1000,
        facecolor="#9dc3e6",
        edgecolor="#1f4e78",
        linewidth=2,
    )
)
axis.axhline(
    0,
    color="#404040",
    linewidth=8,
)
axis.plot(
    [patch_length * 1000 / 2],
    [antenna_width * 1000 / 2],
    "ko",
)
axis.set_aspect("equal")
axis.set_xlabel("Length, mm")
axis.set_ylabel("Width, mm")
axis.set_title("Microstrip 2.4 GHz patch: initial geometry")
axis.grid(True)
figure.tight_layout()
figure.savefig("pcb_patch_geometry.png", dpi=180)
```


<!-- md-listing-results:start -->

![Рис. Е.5 — Геометрія PCB-патчу лістингу Е.3](./images/listings/14_dodatok_e_antenny_listing_03_pcb_patch_geometry.png)

![Рис. Е.6 — Вихідні дані порівняння антенних типів лістингу Е.3](./images/listings/14_dodatok_e_antenny_listing_03_output.svg)

<!-- md-listing-results:end -->

**Лістинг Е.4 — порівняльне зображення антенних конструкцій**

```python
import matplotlib.pyplot as plt
import numpy as np

figure, axes = plt.subplots(2, 2, figsize=(11, 8))
models = (
    axes[0, 0],
    axes[0, 1],
    axes[1, 0],
    axes[1, 1],
)

for axis in models:
    axis.set_aspect("equal")
    axis.axis("off")

models[0].plot([0, 0], [0, 0.44], color="#1f4e78", linewidth=6)
models[0].plot([0, 0], [0.47, 0.91], color="#1f4e78", linewidth=6)
models[0].plot([-0.07, 0.07], [0.44, 0.47], color="#c55a11", linewidth=4)
models[0].plot([-0.02, 0.02], [0.46, 0.46], color="#c55a11", linewidth=3)
models[0].plot([0, 0], [0, -0.05], color="#404040", linewidth=3)
models[0].set_title("Колінеарна 433 МГц")

models[1].plot([-0.35, 0.35], [0, 0], color="#1f4e78", linewidth=5)
models[1].plot([0, 0], [-0.05, 0.05], color="#404040", linewidth=3)
models[1].set_title("Напівхвильовий диполь")

models[2].plot([0, 0], [-0.02, 0.43], color="#1f4e78", linewidth=5)
models[2].add_patch(
    plt.Rectangle((-0.25, -0.12), 0.50, 0.08, color="#404040")
)
models[2].set_title("Чвертьхвильовий штир")

models[3].add_patch(
    plt.Rectangle((0.05, 0.05), 0.70, 0.42, facecolor="#9dc3e6", edgecolor="#1f4e78", linewidth=3)
)
models[3].plot([0.40, 0.40], [0.20, 0.05], color="#c55a11", linewidth=4)
models[3].set_title("Прямокутний PCB-патч 2.4 ГГц")

figure.suptitle("Порівняльні схеми антенних конструкцій")
figure.tight_layout()
figure.savefig("antenna_models.png", dpi=180)
```


<!-- md-listing-results:start -->

![Рис. Е.7 — Порівняльне зображення антенних конструкцій лістингу Е.4](./images/listings/14_dodatok_e_antenny_listing_04_antenna_models.png)

![Рис. Е.8 — Вихідні дані порівняльного моделювання лістингу Е.4](./images/listings/14_dodatok_e_antenny_listing_04_output.svg)

<!-- md-listing-results:end -->
