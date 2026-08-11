"""NAVER WORKS PC 앱 제어 패키지.

이 패키지는 전적으로 Read Only 로 동작한다.
    - 메시지 전송 / 삭제 / 채팅방 나가기 / 설정 변경을 절대 수행하지 않는다.
    - 화면을 읽고, 스크롤하고, 채팅방을 여는 동작만 한다.

Windows 전용 모듈(pywin32, pywinauto, uiautomation)은 import 를 보호해 두었으므로
다른 OS 에서도 Dummy Mode 로 프로그램을 실행할 수 있다.
"""

from naverworks.connector import ConnectionStatus, NaverWorksConnector

__all__ = ["ConnectionStatus", "NaverWorksConnector"]
