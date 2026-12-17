# Daon2_User 프로젝트 지침

이 프로젝트의 대화·산출물은 한국어로 작성하고 사용자를 신산님으로 부른다.

## 정본

- 공통 규칙: D:\Project\PMO\AGENTS.md
- 요구·설계: D:\Project\Daon2_User\docs\daon2-user-studio-design.md
- 실행 계획: D:\Project\Daon2_User\docs\daon2_user_development_plan.md
- 현황·인터뷰·오류·미검증: D:\Project\Daon2_User\WORK_STATUS.md
- WO-N1 작업 계획(작업 단위·검수 기준·인계): NOTEBOOK_WORK_PLAN.md
- WO-N1 작업 상황 보고(단위별 진도): NOTEBOOK_WORK_CHECK.md
- 실제 환경: docs/DEVELOPMENT_ENVIRONMENT.md
- 제품 맥락 요약: PRODUCT.md

### 작업 장소
- 백업 파일과 복구용 폴더는 프로젝트 문서에 지정된 경로에만 생성한다. 생성 전에 실제 절대경로와 쓰기 권한을 확인한다. 지정 경로를 사용할 수 없으면 해당 작업을 보류하고 원인을 보고한다. 임시 폴더, 상위 폴더, 다른 프로젝트로 우회하지 않는다.
- 대화를 worktree 내부에서 생성하거나, worktree를 대화의 기본 작업공간으로 지정·전환하지 않는다. 대화는 프로젝트 정본에 유지하고 worktree는 제거 가능한 부속 작업공간으로만 사용한다. 생성 전에 이 조건을 확인할 수 없거나 도구가 기본 작업공간 지정을 강제하면 생성하지 말고 해당 제약을 보고한다. 정리를 위해 새 대화를 만드는 방식은 사용하지 않는다. 작업 완료에는 worktree 제거 확인을 포함한다.
