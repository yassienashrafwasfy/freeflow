Feature: Labeling in the browser
  The same journeys the backend BDD suite covers, driven through the UI.

  Background:
    Given the server knows the user "ann@x.co" with password "password1"
    And the server has a project "Pets" with the classes "cat, dog"
    And the project has an image "a.png" of 200x100

  # REQ: REQ-UI-001, REQ-PROJ-001
  Scenario: Logging in lists my projects
    Given I open the app
    When I log in as "ann@x.co" with password "password1"
    Then I see the project "Pets"

  # REQ: REQ-UI-001
  Scenario: A wrong password shows an error
    Given I open the app
    When I log in as "ann@x.co" with password "wrongwrong"
    Then I see the error "Email or password is incorrect"

  # REQ: REQ-UI-001, REQ-PROJ-001
  Scenario: Creating a project
    Given I am logged in
    When I create the project "Birds"
    Then I see the project "Birds"

  # REQ: REQ-UI-002, REQ-CLASS-001
  Scenario: Adding a class gives it the next hotkey
    Given I am logged in
    And I opened the project "Pets"
    When I add the class "bird"
    Then I see the class "3. bird"

  # REQ: REQ-UI-002, REQ-IMG-001
  Scenario: Uploading an image
    Given I am logged in
    And I opened the project "Pets"
    When I upload the image "b.png"
    Then the image list shows "b.png"

  # REQ: REQ-UI-002, REQ-LBL-001
  Scenario: Drawing a box with a class hotkey is autosaved
    Given I am logged in
    And I opened the project "Pets"
    When I press the key "2"
    And I draw a box from 10,10 to 40,30
    Then the image "a.png" is saved with a "dog" box at 10,10 sized 30x20

  # REQ: REQ-UI-003
  Scenario: Export links are offered for every format
    Given I am logged in
    And I opened the project "Pets"
    Then I see the export links "coco, yolo, voc"
