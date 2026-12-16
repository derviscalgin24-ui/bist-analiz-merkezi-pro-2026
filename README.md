# BIST Analiz Merkezi PRO — Motor Paketi 1.0

Bu paket mevcut `bist-analiz-merkezi-pro-2026` deposuna **ekleme** içindir; mevcut çalışan `index.html`, piyasa veri toplayıcısı ve PWA dosyalarını silmez/değiştirmez.

## Bu pakette ne var?
- `pro_engine/engine.py`: kalite, değerleme, zamanlama, risk ve veri akışı motorlarını ayrı hesaplar.
- `data/fundamentals.example.json`: KAP finansal verileri için açık şema. Gerçek olmayan örnek finansal rakam içermez.
- `tests/`: kritik güvenlik testleri.
- `.github/workflows/run-analysis.yml`: piyasa verisi iş akışı başarıyla tamamlandıktan sonra analiz üretir; ayrıca elle çalıştırılabilir.

## Önemli veri disiplini
- Mevcut fiyat verisi Yahoo Finance/yfinance ve gün sonu/gecikmeli niteliğindedir; canlı kademe/AKD değildir.
- KAP finansal verileri henüz mevcut uygulamanın `market.json` dosyasında bulunmadığından otomatik AL/SAT üretimi kapalıdır.
- `fundamentals.json` yoksa veya gerekli alanlar eksikse karar `VERI_BEKLE` olur. Sahte bilanço/temettü/kurum verisi üretilmez.
- `flow` motoru AKD/takas kaynağı bağlanana kadar `VERI_YOK` olarak kalır ve puana katılmaz.
- Değerleme, yalnızca pozitif HBK varsa açıkça tahmin olduğu belirtilen referans F/K senaryosu üretir. Bu kesin hedef fiyat değildir.

## Kurulum
1. Depoda `Add file` → `Upload files` seçin.
2. ZIP içindeki klasör ve dosyaları depo köküne yükleyin; var olan dosyaların üzerine yazmayın.
3. `Commit changes` ile kaydedin.
4. GitHub → Actions → `BIST Pro Analysis Engine` → `Run workflow` ile ilk testi çalıştırın.

## Finansal veri şeması
`data/fundamentals.example.json` dosyasını `data/fundamentals.json` olarak kopyalayın. Her şirket için KAP'taki son yayımlanmış finansal tablodan konsolide/solo durumu ve dönem bilgisiyle birlikte şu alanları doldurun: net kâr, özkaynak, aktif toplamı, işletme nakit akışı, yatırım harcaması, nakit, kısa/uzun vadeli finansal borç, HBK ve pay başına defter değeri. Tutarları TL cinsinden girin. Kaynak bildirim URL'sini ekleyin. Rapor dönemi ve veri tarihi mutlaka yazılmalıdır.

## Çıktı
`data/analysis.json` her hisse için beş motorun durumunu, puanını, gerekçelerini ve karar engellerini içerir. Mevcut web arayüzüne bağlama bir sonraki entegrasyon adımıdır.
