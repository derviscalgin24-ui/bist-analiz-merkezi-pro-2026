# BIST Analiz Merkezi PRO — Yeni başlangıç paketi

Bu paket önceki projelerden bağımsız, sıfırdan hazırlanmış yerel çalışan PWA temelidir.

## Açma
- ZIP'i çıkarın.
- `index.html` dosyasını Chrome ile açın.
- Barındırma ortamına (ör. GitHub Pages) yüklendiğinde PWA olarak ana ekrana eklenebilir.

## Mevcut çalışan özellikler
- CSV veri içe aktarma ve cihazda saklama
- Hisse arama ve tablo
- Veri tarihi/kaynak kontrolü ve veri kapsamı göstergesi
- Temel kalite ön elemesi
- Varsayımlı 5 yıllık FCF/DCF senaryosu
- Teknik veri alanları varsa RSI/MACD/ortalama özeti
- Borç/nakit akışı/özsermaye risk kontrolleri
- CSV şablonu indirme

## Henüz bağlı olmayanlar
Canlı BIST fiyatı, otomatik KAP, AKD, aracı kurum dağılımı, takas ve 20/25 kademe derinlik verisi bu pakette çalışır durumda değildir. Bunlar için ilgili veri sağlayıcıların izinli API/abonelik erişimi ve sunucu tarafı entegrasyon gerekir. Uygulama bu verileri varmış gibi göstermez.

## CSV
Şablonu uygulamanın Veri Merkezi sekmesinden indirebilirsiniz. `source` ve `as_of` alanlarını doldurun. Tarih `YYYY-AA-GG` biçiminde olmalıdır.
