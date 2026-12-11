import XCTest
@testable import CharoiteApp

#if os(macOS)
final class BookmarkCommandTests: XCTestCase {
    func testEmptyNoteProducesPlainMarkCommand() {
        XCTAssertEqual(SuflerService.bookmarkCommand(for: ""), "mark")
        XCTAssertEqual(SuflerService.bookmarkCommand(for: "   \n\t  "), "mark")
    }

    func testNoteStripsNewlinesAndNullBytes() {
        XCTAssertEqual(
            SuflerService.bookmarkCommand(for: "  риск по бюджету\nпроверить\r\0  "),
            "mark риск по бюджету проверить"
        )
    }

    func testLongUTF8NoteIsClampedWithinPayloadBudget() {
        let long = String(repeating: "ф", count: 5000)
        let cmd = SuflerService.bookmarkCommand(for: long)
        XCTAssertTrue(cmd.hasPrefix("mark "))
        let payload = String(cmd.dropFirst(5))
        XCTAssertLessThanOrEqual(payload.utf8.count, 8_000)
        XCTAssertFalse(payload.isEmpty)
    }
}
#endif
