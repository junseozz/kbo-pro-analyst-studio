# 자동 갱신 워크플로 보관본

GitHub App 토큰에 `workflows` 권한이 없어서 `.github/workflows/` 파일은 자동으로 올릴 수 없습니다.
그래서 워크플로는 얇게 두고 실제 동작은 `tools/ci_sync.sh` 에 넣어 두었습니다(이건 자동으로 올라갑니다).

## 적용 방법 (한 번만)

1. GitHub에서 새 파일 만들기:
   - 야구: https://github.com/junseozz/kbo-pro-analyst-studio/edit/main/.github/workflows/kbo-auto-sync.yml
   - 배구: https://github.com/junseozz/kovo-pro-analyst-studio/new/main?filename=.github/workflows/kovo-auto-sync.yml
2. 이 폴더의 같은 이름 YAML 내용을 그대로 붙여넣고 커밋합니다.

이후에는 워크플로를 다시 손댈 일이 없습니다. 동작을 바꾸려면 `tools/ci_sync.sh` 만 고치면 됩니다.
