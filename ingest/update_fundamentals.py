parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--checkpoint", type=int, default=10)
    args = parser.parse_args()
    tickers = load_tickers(args.market, args.limit)
    if not tickers:
        raise SystemExit("Hisse listesi boş; çıktı değiştirilmedi.")
    old = read_json(args.output, {}).get("companies", {})
    companies = dict(old)
    updated = failed = preserved = 0
    errors = {}
    def save(complete=False):
        write_json(args.output, dict(as_of=now(), collected_at=now(), source=SOURCE,
                   record_count=len(companies), updated_count=updated, failed_count=failed,
                   preserved_count=preserved, collection_complete=complete, errors=errors,
                   companies=companies))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(collect, t): t for t in tickers}
        for i, f in enumerate(concurrent.futures.as_completed(futures), 1):
            t = futures[f]
            try:
                new = f.result()
                previous = old.get(t)
                # Başarılı fakat daha az eksiksiz aynı dönem kaydını eskiyle değiştirme.
                if previous and previous.get("period") == new["period"] and len(previous.get("quality_missing_fields", [])) < len(new["quality_missing_fields"]):
                    companies[t] = previous
                    preserved += 1
                else:
                    companies[t] = new
                    updated += 1
            except Exception as e:
                failed += 1
                errors[t] = str(e)
                if t in old:
                    companies[t] = old[t]
                    preserved += 1
            if args.checkpoint > 0 and i % args.checkpoint == 0:
                save(False)
            print(f"[{i}/{len(tickers)}] {t} güncel={updated} hata={failed} korunan={preserved}", flush=True)
    save(failed == 0 and args.limit == 0)

if __name__ == "__main__":
    main()
