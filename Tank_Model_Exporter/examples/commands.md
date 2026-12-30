# Примеры команд

Здесь указаны шаблоны, а не реальные пути к установленной игре.

## Один танк из установленного клиента

```powershell
python tank_export.py single `
  --tank "C:\Games\TanksBlitz\Data\3d\Tanks\USSR\Object_140.sc2" `
  --tanks-root "C:\Games\TanksBlitz\Data\3d\Tanks" `
  --out "D:\TankExports\Object_140" `
  --all-skins
```

## Все танки

```powershell
python tank_export.py all `
  --tanks-root "C:\Games\TanksBlitz\Data\3d\Tanks" `
  --out "D:\TankExports\All"
```

## Проверочный запуск для одной модели из общего каталога

```powershell
python tank_export.py all `
  --tanks-root "C:\Games\TanksBlitz\Data" `
  --out "D:\TankExports\SmokeTest" `
  --only "Object_140" `
  --limit 1 `
  --max-tex 512
```

## Распакованный архив конкретного танка

```powershell
python tank_export.py single `
  --tank "D:\Resources\Object_140\Object_140.sc2" `
  --xml "D:\Resources\Object_140\Object_140.xml" `
  --yaml "D:\Resources\Object_140\Object_140.yaml" `
  --collision "D:\Resources\Object_140\ussr-Object_140.sc2" `
  --out "D:\TankExports\Object_140"
```
